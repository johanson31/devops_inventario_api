// =============================================================================
// Pipeline CI/CD de netdevops (Jenkins declarativo)
//   1. Checkout            5. Construcción de imágenes (multi-stage)
//   2. Entorno Python      6. Escaneo de vulnerabilidades (Trivy)
//   3. Calidad y seguridad 7. Validación de playbooks Ansible
//      (flake8, pylint,    8. Despliegue: cambio verificado en el IOS-XE
//       bandit, safety,       + reporte + notificación Webex
//       pip-audit)
//   4. Pruebas (pytest)
// Secretos: solo Jenkins Credentials (iosxe-sandbox, webex-bot-token); se
// inyectan como variables de entorno y se pasan al contenedor con `-e VAR`.
// =============================================================================
pipeline {
    agent any

    options {
        timestamps()
        disableConcurrentBuilds()          // el sandbox es uno solo: un cambio a la vez
        buildDiscarder(logRotator(numToKeepStr: '15'))
        timeout(time: 40, unit: 'MINUTES')
    }

    parameters {
        choice(name: 'METODO', choices: ['restconf', 'netconf', 'ansible'],
               description: 'Herramienta con la que se aplica el cambio')
        choice(name: 'ACCION', choices: ['aplicar', 'eliminar'], description: 'Aplicar o revertir las loopbacks')
        string(name: 'IOSXE_HOST', defaultValue: 'devnetsandboxiosxec8k.cisco.com',
               description: 'Equipo IOS-XE (DevNet Always-On)')
        booleanParam(name: 'DESPLEGAR', defaultValue: true, description: 'Ejecutar el cambio en el equipo')
    }

    environment {
        IMAGEN         = 'netdevops'
        TAG            = "${env.BUILD_NUMBER}"
        TRIVY_IMAGE    = 'aquasec/trivy:0.58.1'    // versión fijada: no se usa :latest
        TRIVY_DB       = 'ghcr.io/aquasecurity/trivy-db:2'   // repositorio oficial (el mirror por defecto es lento)
        WEBEX_ROOM_TITLE = 'NetDevOps - Inventario'
    }

    stages {
        stage('Checkout') {
            steps {
                checkout scm
                sh 'git log -1 --pretty="%h %an: %s"'
            }
        }

        stage('Entorno Python') {
            steps {
                sh '''
                    python3 -m venv .venv
                    .venv/bin/pip install -q --upgrade pip
                    .venv/bin/pip install -q -r requirements-dev.txt
                '''
            }
        }

        stage('Calidad y seguridad') {
            parallel {
                stage('Lint (flake8)') {
                    steps { sh '.venv/bin/flake8 netdevops inventario_red main.py api_simulada tests' }
                }
                stage('Lint (pylint)') {
                    // Umbral en .pylintrc (fail-under=9.0); hoy el paquete obtiene 10/10
                    steps { sh '.venv/bin/pylint netdevops' }
                }
                stage('SAST (bandit)') {
                    steps { sh '.venv/bin/bandit -r netdevops inventario_red api_simulada main.py -ll' }
                }
                stage('Dependencias (pip-audit)') {
                    steps { sh '.venv/bin/pip-audit -r requirements.txt --strict' }
                }
                stage('Dependencias (safety)') {
                    // Base pública de PyUp (no requiere cuenta); pip-audit usa la base OSV/PyPI.
                    // venv propio: las dependencias de la app (httpx2 de virl2_client) no deben
                    // mezclarse con las de la herramienta de seguridad.
                    steps {
                        sh '''
                            python3 -m venv .venv-safety
                            .venv-safety/bin/pip install -q "safety>=3,<4"
                            .venv-safety/bin/safety check -r requirements.txt --full-report
                        '''
                    }
                }
                stage('Estado deseado y topología CML') {
                    steps {
                        sh '.venv/bin/python -m netdevops validar-estado'
                        sh '.venv/bin/python -m netdevops cml validar'
                    }
                }
            }
        }

        stage('Pruebas') {
            steps {
                sh '.venv/bin/pytest --junitxml=junit.xml --cov=netdevops --cov-report=term --cov-report=xml'
            }
            post { always { junit 'junit.xml' } }
        }

        stage('Construir imágenes') {
            steps {
                sh '''
                    docker build --target runtime --build-arg VERSION=3.0.${TAG} \
                        -t ${IMAGEN}:${TAG} -t ${IMAGEN}:latest .
                    docker build --target ansible -t ${IMAGEN}-ansible:${TAG} .
                    docker image ls ${IMAGEN}
                    docker image inspect ${IMAGEN}:${TAG} --format 'Usuario: {{.Config.User}}'
                '''
            }
        }

        stage('Escaneo de imagen (Trivy)') {
            steps {
                sh '''
                    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache \
                        ${TRIVY_IMAGE} image --no-progress --scanners vuln --db-repository ${TRIVY_DB} \
                        --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 ${IMAGEN}:${TAG}
                '''
            }
        }

        stage('Validar playbooks') {
            steps {
                sh 'docker run --rm ${IMAGEN}-ansible:${TAG} --syntax-check playbooks/loopbacks.yml'
                sh 'docker run --rm ${IMAGEN}-ansible:${TAG} --syntax-check playbooks/cml_loopbacks.yml'
                sh 'docker run --rm ${IMAGEN}-ansible:${TAG} --syntax-check playbooks/inventario.yml'
                sh 'docker run --rm ${IMAGEN}-ansible:${TAG} --syntax-check playbooks/respaldo.yml'
            }
        }

        stage('Despliegue verificado') {
            when { expression { params.DESPLEGAR } }
            steps {
                withCredentials([
                    usernamePassword(credentialsId: 'iosxe-sandbox',
                                     usernameVariable: 'IOSXE_USER', passwordVariable: 'IOSXE_PASSWORD'),
                    string(credentialsId: 'webex-bot-token', variable: 'WEBEX_TOKEN')
                ]) {
                    sh '''
                        export IOSXE_HOST="${IOSXE_HOST}"
                        if [ "${METODO}" = "ansible" ]; then
                            scripts/ejecutar_contenedor.sh ${IMAGEN}-ansible:${TAG} \
                                playbooks/loopbacks.yml -e loopbacks_accion=${ACCION}
                            # Auditoría independiente del playbook (RESTCONF), también para la reversión
                            scripts/ejecutar_contenedor.sh ${IMAGEN}:${TAG} verificar --metodo ansible --accion ${ACCION}
                        else
                            scripts/ejecutar_contenedor.sh ${IMAGEN}:${TAG} ${ACCION} --metodo ${METODO}
                        fi
                    '''
                }
            }
        }
    }

    post {
        always {
            archiveArtifacts artifacts: 'reportes/**', allowEmptyArchive: true
        }
        failure {
            withCredentials([string(credentialsId: 'webex-bot-token', variable: 'WEBEX_TOKEN')]) {
                sh '''
                    docker run --rm -e WEBEX_TOKEN -e WEBEX_ROOM_TITLE ${IMAGEN}:latest notificar \
                        --mensaje "❌ Pipeline **${JOB_NAME} #${BUILD_NUMBER}** falló en Jenkins (${METODO}/${ACCION})." \
                        || true
                '''
            }
        }
        success {
            echo "Pipeline OK: imagen ${IMAGEN}:${TAG} probada, escaneada y desplegada"
        }
        cleanup {
            sh 'docker image prune -f --filter "until=168h" || true'
        }
    }
}
