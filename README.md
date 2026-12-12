[![Django Prod](https://github.com/nc2U/ibs/actions/workflows/ci-cd-django-helm-prod.yml/badge.svg)](https://github.com/nc2U/ibs/actions/workflows/ci-cd-django-helm-prod.yml)
[![Vue Prod](https://github.com/nc2U/ibs/actions/workflows/ci-cd-vue-static-prod.yml/badge.svg)](https://github.com/nc2U/ibs/actions/workflows/ci-cd-vue-static-prod.yml)
[![Flutter Prod](https://github.com/nc2U/ibs/actions/workflows/ci-cd-flutter-prod.yml/badge.svg)](https://github.com/nc2U/ibs/actions/workflows/ci-cd-flutter-prod.yml)
[![CI Verify](https://github.com/nc2U/ibs/actions/workflows/ci-verify.yml/badge.svg)](https://github.com/nc2U/ibs/actions/workflows/ci-verify.yml)
![License](https://img.shields.io/github/license/nc2U/ibs)
![Last Commit](https://img.shields.io/github/last-commit/nc2U/ibs)
![Issues](https://img.shields.io/github/issues/nc2U/ibs)
![Stars](https://img.shields.io/github/stars/nc2U/ibs)
![Forks](https://img.shields.io/github/forks/nc2U/ibs)

# IBS (Integrated Business System)

IBS is an integrated enterprise management platform for real estate development and construction projects, contracts, payments, cash flow, electronic approvals, internal messaging, and collaborative workspaces.

## Repository Structure & Tech Stack

| Component | Path | Tech Stack |
| :--- | :--- | :--- |
| **Backend API & ASGI** | `app/django/` | Django 6.1 (Python 3.14), DRF + SimpleJWT, Daphne (ASGI + Channels WebSocket), Celery + Redis, PostgreSQL 18 (`pg_trgm`) |
| **Web Frontend** | `app/vue/` | Vue 3.5, Vite 7, TypeScript 5.8, Vuetify 4, CoreUI, Pinia, Vitest |
| **User Manual** | `app/vue/docs/` | VitePress operations and user manual |
| **Mobile App** | `app/flutter/` | Flutter (`mobile_ibs`, Dart `>=3.9.2 <4.0.0`), Riverpod, GoRouter |
| **Infrastructure & CI/CD** | `deploy/` | Docker Compose, multi-stage Dockerfiles, Kubernetes/K3s Helm chart (`cnpg`, `web`, `redis`, `nginx`), kubectl manifests, deploy/backup scripts |
| **Local Volumes** | `volume/` | Local persistence, database backups, and PostgreSQL initialization scripts |

---

## Local Development (Docker Compose)

### Prerequisites

- Docker with Compose v2 (`docker compose`)
- Node.js 24+ with `pnpm` 11+ (for Vue frontend and VitePress manual)
- Flutter SDK `>=3.47.0` (optional, for mobile development)

### 1. Clone the Repository

```bash
git clone https://github.com/nc2U/ibs.git
cd ibs
```

### 2. Configure Django Environment (`.env`)

Create `app/django/.env` **before** starting Docker Compose, as both `web` and `celery` containers load it via `env_file`.

```bash
cp app/django/env app/django/.env
```

Edit `app/django/.env` using [`app/django/env`](app/django/env) as a reference:

- **Core Django**:
  - `SECRET_KEY` (required; random string of at least 50 characters)
  - `RRN_ENCRYPTION_KEYS` (required in production; Fernet key(s) for contractor RRN encryption, comma-separated for key rotation)
  - `RRN_HASH_KEY` (optional; HMAC-SHA256 secret for RRN deduplication, defaults to the first key in `RRN_ENCRYPTION_KEYS`)
  - `DEBUG` (`True` for local dev, `False` for production)
  - `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` (comma-separated)
- **Database**:
  - `DATABASE_TYPE` (`postgres`), `DATABASE_NAME`, `DATABASE_USER`, `DATABASE_PASSWORD`
  - Note: [`deploy/docker-compose.yml`](deploy/docker-compose.yml) sets container-level `DATABASE_*`, `REDIS_URL`, `CELERY_*`, and `DJANGO_SETTINGS_MODULE=_config.settings` overrides for local containers.
- **Domain & Email**:
  - `DOMAIN_HOST`, `DOMAIN_NAME`, `SESSION_COOKIE_DOMAIN`, `CSRF_COOKIE_DOMAIN`
  - `EMAIL_HOST`, `EMAIL_PORT` (default `587`), `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`
- **Optional Integrations**:
  - **Object Storage (MinIO / S3)**: `AWS_STORAGE_BUCKET_NAME`, `AWS_S3_ACCESS_KEY_ID`, `AWS_S3_SECRET_ACCESS_KEY`, `AWS_S3_ENDPOINT_URL`, `AWS_REGION`, `AWS_QUERYSTRING_EXPIRE` (falls back to local `FileSystemStorage` when unset)
  - **Firebase Push (FCM)**: `FIREBASE_CREDENTIALS_BASE64`
  - **SMS (iwinv)**: `IWINV_API_KEY`, `IWINV_AUTH_KEY`, `IWINV_REGISTERED_SENDER_NUMBERS`
  - **AI (Gemini)**: `GEMINI_API_KEY`
  - **B2B Bank API (CODEF)**: `CODEF_CLIENT_ID`, `CODEF_CLIENT_SECRET`, `CODEF_HOST`, `CODEF_PUBLIC_KEY`
  - **GitHub API Dispatch**: `GITHUB_TOKEN`

### 3. Prepare `deploy/docker-compose.yml`

If setting up from the template, copy [`deploy/.docker-compose.yml`](deploy/.docker-compose.yml) to [`deploy/docker-compose.yml`](deploy/docker-compose.yml) and update the database credentials as needed:

```bash
cp deploy/.docker-compose.yml deploy/docker-compose.yml
```

The Compose stack runs 5 services:

- `postgres`: PostgreSQL database (`Asia/Seoul`)
- `redis`: `redis:7-alpine` (cache, Celery broker/backend, Channels layer)
- `web`: Django 6.1 on Python 3.14 + Daphne ASGI (`_config.asgi:application`, `DJANGO_SETTINGS_MODULE=_config.settings`)
- `celery`: Celery worker (`celery -A _config worker --loglevel=info --concurrency=4`)
- `nginx`: Reverse proxy on port `80`, mounting `app/django/static` and `app/django/media`

### 4. Build and Start Containers

```bash
docker compose -f deploy/docker-compose.yml up -d --build
```

### 5. Run Migrations, Static Files & Verification

> **Note**: IBS uses `GinIndex` in Django models, which requires the PostgreSQL `pg_trgm` extension (`CREATE EXTENSION IF NOT EXISTS pg_trgm;`) enabled on both `template1` and your target database.

Run database migrations inside the `web` container:

```bash
docker compose -f deploy/docker-compose.yml exec web sh migrate.sh
```

- `sh migrate.sh` runs `python manage.py migrate --database=default`.
- Use `sh migrate.sh -m` only when intentionally generating new model migrations (`makemigrations` + `migrate`).

Collect static files:

```bash
docker compose -f deploy/docker-compose.yml exec web python manage.py collectstatic --noinput
```

(Optional) Load initial seed data:

```bash
docker compose -f deploy/docker-compose.yml exec web sh -c "cd ibs/fixtures && sh loaddata.sh"
```

Run Django system checks, migration checks, and tests:

```bash
docker compose -f deploy/docker-compose.yml exec web python manage.py check
docker compose -f deploy/docker-compose.yml exec web python manage.py makemigrations --check --dry-run
docker compose -f deploy/docker-compose.yml exec web python manage.py test --noinput
```

---

## Frontend & User Manual (Vue 3 / VitePress)

All frontend commands run inside `app/vue/`:

```bash
cd app/vue
pnpm install
```

### Development & Build

```bash
pnpm dev                   # Start Vite dev server
pnpm build                 # Run type-check and build-only in parallel (outputs to app/django/static/dist)
```

### Lint, Type Check & Unit Tests

```bash
pnpm lint:check            # ESLint check (CI gate; use `pnpm lint` to auto-fix)
pnpm type-check            # TypeScript check (vue-tsc --noEmit)
pnpm exec vitest run       # Single-run unit tests (avoid `pnpm test:unit`, which starts watch mode)
```

### User Manual (VitePress)

```bash
pnpm docs:dev              # Start VitePress dev server
pnpm docs:build            # Build static manual docs
```

---

## Mobile App (Flutter)

All mobile commands run inside `app/flutter/`:

```bash
cd app/flutter
flutter pub get
flutter analyze
flutter test
flutter run
```

---

## Deployment on Kubernetes (K3s + Helm)

### Requirements

- Kubernetes / K3s cluster
- `kubectl` and Helm 3
- CI/CD host with SSH access and `kubeconfig` configured
- NFS storage server and MinIO / S3-compatible object storage
- Registered domain and DNS records pointing to your ingress
- GitHub repository with Actions enabled
- Docker Hub account (`nc2u/django`)
- Slack Incoming Webhook URL (optional, for CI/CD notifications)

### 1. Cluster Prerequisites (Add-ons)

Install the cluster-level controllers once before deploying the IBS Helm chart.

#### cert-manager

Install `v1.17.4` (`v1.17.*` is recommended over `v1.18.*` for compatibility with the current `ingress-nginx` release). See [`deploy/kubectl/README.md`](deploy/kubectl/README.md) for `ClusterIssuer` and TLS setup.

```bash
kubectl apply -f https://github.com/cert-manager/cert-manager/releases/download/v1.17.4/cert-manager.crds.yaml

helm repo add jetstack https://charts.jetstack.io --force-update
helm install cert-manager jetstack/cert-manager \
  --namespace cert-manager \
  --version v1.17.4 \
  --create-namespace
```

#### ingress-nginx

```bash
helm repo add ingress-nginx https://kubernetes.github.io/ingress-nginx
helm repo update
helm install ingress-nginx ingress-nginx/ingress-nginx \
  --namespace ingress-nginx \
  --create-namespace
```

#### CloudNativePG Operator (`cnpg`)

Required by the [`deploy/helm/charts/cnpg`](deploy/helm/charts/cnpg/README.md) subchart:

```bash
helm repo add cnpg https://cloudnative-pg.github.io/charts
helm repo update
helm install cnpg-operator cnpg/cloudnative-pg \
  --namespace cnpg-system \
  --create-namespace
```

> **Note**: `nfs-subdir-external-provisioner` is automatically installed into `kube-system` by the initial setup workflows and deploy scripts if not already present.

### 2. Option A — Automated Deployment via GitHub Actions (Recommended)

#### Repository Secrets

Configure the following secrets in **Settings > Secrets and variables > Actions**:

| Category | Secrets |
| :--- | :--- |
| **Kubernetes & CI/CD Host** | `KUBE_CONFIG`, `CICD_HOST`, `CICD_USER`, `CICD_PASS`, `CICD_PATH` |
| **NFS Storage** | `NFS_HOST`, `NFS_USER`, `NFS_PASS`, `NFS_PATH`, `NFS_SERVER` *(optional; defaults to `CICD_HOST`)* |
| **Database, Domain & Mail** | `DATABASE_PASS`, `DOMAIN_NAME`, `EMAIL_HOST`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_DEFAULT_FROM` |
| **Registry & Notifications** | `DOCKERHUB_USER`, `DOCKERHUB_TOKEN`, `SLACK_INCOMING_URL` |
| **Object Storage (MinIO / S3)** | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` *(Prod)*; `DEV_AWS_ACCESS_KEY_ID`, `DEV_AWS_SECRET_ACCESS_KEY` *(Dev)* |
| **Flutter Distribution** *(optional)* | `FLUTTER_ENV_PROD`, `FLUTTER_ENV_DEV`, `FIREBASE_CREDENTIAL_JSON`, `FIREBASE_ANDROID_APP_ID`, `FIREBASE_IOS_APP_ID`, `FIREBASE_IOS_APP_ID_PROD`, `ANDROID_KEYSTORE_BASE64`, `KEYSTORE_PASSWORD`, `KEY_ALIAS`, `KEY_PASSWORD`, `PLAY_STORE_JSON_KEY`, `APPLE_CERTIFICATE_BASE64`, `APPLE_CERTIFICATE_PASSWORD`, `APPLE_PROVISION_PROFILE_BASE64`, `KEYCHAIN_PASSWORD` |

#### Initial Setup

1. Open the **Actions** tab in your GitHub repository.
2. Run **[`_[Prod] Initial Setup`](.github/workflows/_init-install-setup-prod.yml)** (or **[`_[Dev] Initial Setup`](.github/workflows/_init-install-setup-dev.yml)**) via `workflow_dispatch`.
3. Verify pods and CloudNativePG cluster status on the cluster (`kubectl get pods -n ibs-prod`).

#### CI/CD Workflows

| Workflow | File | Purpose |
| :--- | :--- | :--- |
| **[CI] Verify (Django, Vue & Flutter)** | [`ci-verify.yml`](.github/workflows/ci-verify.yml) | PR/push verification gate and reusable `workflow_call` |
| **[Prod] / [Dev] Django App + Helm Deploy** | [`ci-cd-django-helm-prod.yml`](.github/workflows/ci-cd-django-helm-prod.yml), [`ci-cd-django-helm-dev.yml`](.github/workflows/ci-cd-django-helm-dev.yml) | Builds `nc2u/django` and deploys Helm release (`master` -> `ibs-prod`, `develop` -> `ibs-dev`) |
| **[Prod] / [Dev] Vue Build & Deploy** | [`ci-cd-vue-static-prod.yml`](.github/workflows/ci-cd-vue-static-prod.yml), [`ci-cd-vue-static-dev.yml`](.github/workflows/ci-cd-vue-static-dev.yml) | Builds static assets, performs atomic `dist` symlink swap, and rolls out `nginx` -> `web` |
| **[Prod] / [Dev] Flutter App Distribution** | [`ci-cd-flutter-prod.yml`](.github/workflows/ci-cd-flutter-prod.yml), [`ci-cd-flutter-dev.yml`](.github/workflows/ci-cd-flutter-dev.yml) | Manual mobile build and Firebase / Play Store / App Store distribution |
| **Operations & Security** | [`manual-image-build.yml`](.github/workflows/manual-image-build.yml), [`manual-db-backup.yml`](.github/workflows/manual-db-backup.yml), [`sync-db-prod-dev.yml`](.github/workflows/sync-db-prod-dev.yml), [`codeql-analysis.yml`](.github/workflows/codeql-analysis.yml) | Manual no-cache rebuilds, CNPG S3 backups, Prod-to-Dev DB/media sync, CodeQL scanning |

### 3. Option B — Manual Deployment on CI/CD Server

#### Prepare NFS Storage Directories

```bash
ssh <nfs_user>@<nfs_host>
mkdir -p /mnt/nfs/ibs/prod/app/django/media /mnt/nfs/ibs/prod/volume/backups
chmod -R 775 /mnt/nfs/ibs/prod/app/django
```

#### Prepare CI/CD Server Directory & `.env`

```bash
ssh <cicd_user>@<cicd_host>
mkdir -p /mnt/nfs/ibs/prod   # <CICD_PATH>/prod
cd /mnt/nfs/ibs/prod
git clone https://github.com/nc2U/ibs.git .

cp app/django/env app/django/.env
# Edit app/django/.env with production values
```

#### Customize Helm Values and Deploy

Copy [`deploy/helm/values-prod.yaml`](deploy/helm/values-prod.yaml) to `deploy/helm/values-prod-custom.yaml` (or keep it in `deploy/values-prod-custom.yaml` with a symlink into `deploy/helm/`), configure `global.*`, `cnpg.*`, `nginx.ingress.*`, and `web.*`, and run [`deploy/helm/scripts/prod-deploy.sh`](deploy/helm/scripts/prod-deploy.sh):

```bash
cd deploy/helm
cp values-prod.yaml values-prod-custom.yaml
# Edit values-prod-custom.yaml with your cluster, CNPG, S3, and ingress values

bash scripts/prod-deploy.sh
```

`scripts/prod-deploy.sh` loads `app/django/.env`, installs `nfs-subdir-external-provisioner` if missing, applies `deploy/kubectl/class-roles`, preserves the running `web` image tag when `IMAGE_TAG` is unset, and runs `helm upgrade ibs . -f ./values-prod-custom.yaml --install -n ibs-prod`.

For manual/S3 backup, PITR restore, and migration reset procedures, see [`deploy/helm/scripts/README.md`](deploy/helm/scripts/README.md).

#### Post-Deploy Manual Maintenance Commands

```bash
kubectl exec -it -n ibs-prod <web-pod> -- sh migrate.sh
kubectl exec -it -n ibs-prod <web-pod> -- python manage.py collectstatic --noinput
```

---

## References

- [Python](https://www.python.org/)
- [Django](https://www.djangoproject.com/)
- [Django REST Framework](https://www.django-rest-framework.org/)
- [Vue.js](https://vuejs.org/)
- [Vite](https://vitejs.dev/)
- [Flutter](https://flutter.dev/)
- [Docker](https://www.docker.com/)
- [Docker Compose](https://docs.docker.com/compose/)
- [Kubernetes](https://kubernetes.io/docs/home/)
- [Helm](https://helm.sh/docs/)
- [CloudNativePG](https://cloudnative-pg.io/)
- [Nginx](https://www.nginx.com/)
- [PostgreSQL](https://www.postgresql.org/)
- [Redis](https://redis.io/)
- [Node.js](https://nodejs.org/)
- [pnpm](https://pnpm.io/)
