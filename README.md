# ShoppingLive Infra

ShoppingLive의 로컬 개발 환경과 쿠버네티스 배포 구성을 관리합니다. 서비스 소개와 백엔드 구조는 [Backend](https://github.com/2026-2-rising-sun/Backend)에 있어요.

[Backend](https://github.com/2026-2-rising-sun/Backend) · [Frontend](https://github.com/2026-2-rising-sun/Frontend) · [Infra 가이드](https://app.notion.com/p/3ec226545d15811087c4c552be01e341)

## 구성

```
Infra/
├── local/           로컬 전체 실행(demo.sh), Docker Compose 미들웨어
├── k8s/             kustomize base와 overlays(dev, perf, demo)
├── platform/        kind 플랫폼 구성(Gateway API, Envoy Gateway, Strimzi)
├── observability/   로그·메트릭·트레이스
├── analytics/       ClickHouse 지표 테이블과 Kafka 적재
├── terraform/       AWS 인프라 (골격)
├── argocd/          GitOps 배포 (골격)
├── tests/           E2E·성능 테스트 (골격)
└── docs/            런북, 성능 측정 기록
```

## 기술 스택

![Docker](https://img.shields.io/badge/Docker_Compose-2496ED?style=flat-square&logo=docker&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-326CE5?style=flat-square&logo=kubernetes&logoColor=white)
![kind](https://img.shields.io/badge/kind-326CE5?style=flat-square&logoColor=white)
![Envoy](https://img.shields.io/badge/Envoy_Gateway-AC6199?style=flat-square&logo=envoyproxy&logoColor=white)
![Kafka](https://img.shields.io/badge/Kafka_(Strimzi)-231F20?style=flat-square&logo=apachekafka&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=flat-square&logo=postgresql&logoColor=white)
![Elasticsearch](https://img.shields.io/badge/Elasticsearch-005571?style=flat-square&logo=elasticsearch&logoColor=white)
![ClickHouse](https://img.shields.io/badge/ClickHouse-FFCC01?style=flat-square&logo=clickhouse&logoColor=black)
![Prometheus](https://img.shields.io/badge/Prometheus-E6522C?style=flat-square&logo=prometheus&logoColor=white)
![Grafana](https://img.shields.io/badge/Grafana-F46800?style=flat-square&logo=grafana&logoColor=white)
![Terraform](https://img.shields.io/badge/Terraform-7B42BC?style=flat-square&logo=terraform&logoColor=white)

## 시작하기

샘플 데이터가 들어간 전체 서비스를 한 번에 띄울 때는 `local/demo.sh`를 씁니다. Docker, Java 21, Node.js 24, Python 3을 준비하고 세 저장소를 같은 폴더에 받아 주세요. Backend와 Frontend는 `dev` 브랜치를 써요.

```sh
git clone -b dev https://github.com/2026-2-rising-sun/Backend.git
git clone -b dev https://github.com/2026-2-rising-sun/Frontend.git
git clone https://github.com/2026-2-rising-sun/Infra.git
cd Infra
local/demo.sh up     # http://127.0.0.1:5173. 처음 실행은 빌드와 이미지 받기로 10분 이상 걸려요
local/demo.sh down   # 내리기. 데이터는 남아요
```

백엔드를 호스트에서 직접 실행할 때는 미들웨어만 Compose로 띄웁니다. `local/.env`는 처음 한 번만 만들고 `<set-a-local-password>` 자리에 로컬 전용 비밀번호를 채워 주세요. `demo.sh`가 만든 `.env`를 다시 복사해 덮어쓰면 기존 볼륨의 비밀번호와 달라져 앱이 DB에 붙지 못해요.

```sh
cp local/.env.example local/.env   # 처음 한 번만
docker compose -f local/docker-compose.yml up -d
```

자세한 준비 과정은 [Compose 안내](local/README.md)에 있어요.

## 문서

- [쿠버네티스 구성과 서비스 진입점](k8s/README.md)
- [관측 환경](docs/observability-phase1.md) · [런북](docs/runbooks/README.md) · [성능 측정](docs/performance/README.md)
- [P2 문서 모음](https://app.notion.com/p/3ec226545d158172991cd0137f4c7132)
