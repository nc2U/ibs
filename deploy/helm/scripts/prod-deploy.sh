#!/usr/bin/env bash
set -e

# .env 스크립트가 있는 디렉터리 경로 계산
# scripts/ -> helm/ 로 이동
SCRIPT_PATH="$(cd "$(dirname "$0")" && pwd)"
CURR_DIR="$(cd "$SCRIPT_PATH/.." && pwd)"
SCRIPT_DIR="$(cd "$CURR_DIR/../../app/django" && pwd)"

# KUBECONFIG 위치 지정 (~/.kube/config 우선 참조)
if [ -f "$HOME/.kube/config" ]; then
  export KUBECONFIG="$HOME/.kube/config"
fi

RELEASE_NAME="${HELM_RELEASE_NAME:-ibs}"

# .env 수동 로딩 (POSIX 호환)
if [ -f "$SCRIPT_DIR/.env" ]; then
  while IFS='=' read -r key value || [ -n "$key" ]; do
    case "$key" in
      ''|\#*) ;; # Ignore blank lines or comments
      *)
        # Remove quotes and export
        clean_key="$(echo "$key" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
        clean_value="$(echo "$value" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//')"
        export "$clean_key=$clean_value"
        ;;
    esac
  done < "$SCRIPT_DIR/.env"

  # values-prod-custom.yaml 존재 여부 확인
  if [ -e "$CURR_DIR/values-prod-custom.yaml" ]; then
    # Helm repo 등록 여부 확인 후 추가
    if ! helm repo list | grep -q 'nfs-subdir-external-provisioner'; then
      helm repo add nfs-subdir-external-provisioner https://kubernetes-sigs.github.io/nfs-subdir-external-provisioner
    fi
    # Helm nfs-provisioner 설치 여부 확인 후 설치
    if ! helm status nfs-subdir-external-provisioner -n kube-system >/dev/null 2>&1; then
      helm upgrade --install nfs-subdir-external-provisioner \
        nfs-subdir-external-provisioner/nfs-subdir-external-provisioner \
          -n kube-system \
          --set nfs.server=${CICD_HOST} \
          --set nfs.path=/mnt/nfs-subdir-external-provisioner \
          --set storageClass.archiveOnDelete=false
    fi

    # Pending 락 및 이전 migration-job/pod 자동 강제 청소
    kubectl delete secret -n ibs-prod -l owner=helm,status=pending-upgrade --ignore-not-found=true 2>/dev/null || true
    kubectl delete job -n ibs-prod -l app.kubernetes.io/component=migration --ignore-not-found=true 2>/dev/null || true
    kubectl delete pod -n ibs-prod -l app.kubernetes.io/component=migration --ignore-not-found=true 2>/dev/null || true
    if kubectl get cluster postgres -n ibs-prod > /dev/null 2>&1; then
      kubectl label cluster postgres -n ibs-prod app.kubernetes.io/managed-by=Helm --overwrite || true
      kubectl annotate cluster postgres -n ibs-prod meta.helm.sh/release-name=${RELEASE_NAME} meta.helm.sh/release-namespace=ibs-prod --overwrite || true
    fi
    # 기존 Hook 기반 리소스(ConfigMap, Secret, ServiceAccount) 및 CNPG 앱 Secret을 Helm 일반 관리 리소스로 일회성 편입
    for res in configmap/web-config secret/web-db-auth serviceaccount/web secret/postgres-app; do
      if kubectl get "$res" -n ibs-prod > /dev/null 2>&1; then
        kubectl label "$res" -n ibs-prod app.kubernetes.io/managed-by=Helm --overwrite || true
        kubectl annotate "$res" -n ibs-prod meta.helm.sh/release-name=${RELEASE_NAME} meta.helm.sh/release-namespace=ibs-prod --overwrite || true
      fi
    done
    # Celery selector 분리(web -> web-celery) 전환 시 immutable selector 충돌 방지
    CELERY_SEL_NAME=$(kubectl get deployment web-celery -n ibs-prod -o jsonpath='{.spec.selector.matchLabels.app\.kubernetes\.io/name}' 2>/dev/null || true)
    if [ "$CELERY_SEL_NAME" = "web" ]; then
      echo "Recreating deployment/web-celery to migrate immutable selector labels..."
      kubectl delete deployment web-celery -n ibs-prod --ignore-not-found=true || true
    fi
    # Redis strategy 전환(RollingUpdate -> Recreate) 시 Helm SSA rollingUpdate 필드 충돌 방지
    REDIS_STRATEGY=$(kubectl get deployment redis -n ibs-prod -o jsonpath='{.spec.strategy.type}' 2>/dev/null || true)
    if [ "$REDIS_STRATEGY" = "RollingUpdate" ]; then
      echo "Patching deployment/redis strategy from RollingUpdate -> Recreate..."
      kubectl patch deployment redis -n ibs-prod --type=merge -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null}}}' || true
    fi
    # Nginx service 전환(LoadBalancer -> ClusterIP) 시 Helm SSA nodePort 필드 충돌 방지
    NGINX_SVC_TYPE=$(kubectl get service nginx -n ibs-prod -o jsonpath='{.spec.type}' 2>/dev/null || true)
    if [ "$NGINX_SVC_TYPE" = "LoadBalancer" ]; then
      NGINX_SVC_PORT=$(kubectl get service nginx -n ibs-prod -o jsonpath='{.spec.ports[0].port}' 2>/dev/null || true)
      echo "Migrating service/nginx type from LoadBalancer -> ClusterIP (port ${NGINX_SVC_PORT})..."
      kubectl patch service nginx -n ibs-prod --type=strategic \
        -p "{\"spec\":{\"type\":\"ClusterIP\",\"allocateLoadBalancerNodePorts\":null,\"externalTrafficPolicy\":null,\"ports\":[{\"port\":${NGINX_SVC_PORT},\"protocol\":\"TCP\",\"nodePort\":null}]}}" \
        || kubectl delete service nginx -n ibs-prod --ignore-not-found=true || true
    fi
    kubectl apply -f "$CURR_DIR/../kubectl/class-roles"
    cd "$CURR_DIR"
    # IMAGE_TAG가 미지정된 경우(예: Helm 전용 변경) 기존 실행 중인 web 태그를 유지하여 의도치 않은 :latest 롤백을 방지합니다.
    if [ -z "${IMAGE_TAG:-}" ]; then
      CURRENT_WEB_IMAGE=$(kubectl get deployment web -n ibs-prod -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)
      if [ -n "$CURRENT_WEB_IMAGE" ] && echo "$CURRENT_WEB_IMAGE" | grep -q ':'; then
        IMAGE_TAG="${CURRENT_WEB_IMAGE##*:}"
        echo "Detected active web image tag: ${IMAGE_TAG}"
      fi
    fi

    IMAGE_TAG_ARGS=""
    if [ -n "${IMAGE_TAG:-}" ]; then
      IMAGE_TAG_ARGS="--set web.image.tag=${IMAGE_TAG} --set nginx.web.image.tag=${IMAGE_TAG}"
      echo "Using image tag: ${IMAGE_TAG}"
    else
      echo "IMAGE_TAG not set, using default tag from values (latest)"
    fi
    helm upgrade ${RELEASE_NAME} . -f ./values-prod-custom.yaml \
      ${IMAGE_TAG_ARGS} \
      --install -n ibs-prod --create-namespace --history-max 5 --timeout 20m
  else
    echo "values-prod-custom.yaml file not found in Current directory."
    exit 1
  fi
else
  echo ".env file not found in $SCRIPT_DIR"
  exit 1
fi

exit 0
