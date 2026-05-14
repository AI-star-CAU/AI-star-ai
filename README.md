# AIT AI

[GitHub](https://github.com/AI-star-CAU/AI-star-ai) ·
[Dashboard](https://ait.hanbin5.com) ·
[Swagger](https://ait.hanbin5.com/swagger) ·
[OpenAPI JSON](https://ait.hanbin5.com/openapi.json)

AIT AI는 AI-star 서비스에서 사용할 로컬 GPU 기반 LLM 추론 API입니다. 클라이언트는
항상 Dashboard Adapter API로 요청해야 하며, 내부 worker 포트(`8101`)는 외부에서 직접
호출하지 않습니다.

## 클라이언트가 먼저 알 것

- 운영 Base URL: `https://ait.hanbin5.com`
- 로컬 개발 Base URL: `http://127.0.0.1:8765`
- 클라이언트 API prefix: `/api/v1`
- 스트리밍 추천 엔드포인트: `POST /api/v1/ai/completions/stream`
- 일반 JSON 응답 엔드포인트: `POST /api/v1/ai/completions`
- API 문서: `/swagger`, `/openapi.json`

Dashboard Adapter는 다음 일을 대신 처리합니다.

- 서버가 활성 상태인지 확인합니다.
- API key와 Cloudflare Access 인증을 확인합니다.
- 요청을 로컬 worker로 프록시합니다.
- worker 포트와 프로세스 정보를 외부 클라이언트로부터 숨깁니다.

worker가 꺼져 있거나 서버가 비활성 상태이면 추론 요청은 실패합니다. 사람이
Dashboard에서 `Start`를 눌러 worker를 켜고, admin이 필요하면 `Activate`로 요청 허용
상태를 켭니다.

## 인증

운영 환경에서는 보통 Cloudflare Access Service Token과 앱 레벨 API key를 함께
보냅니다.

```http
Content-Type: application/json
CF-Access-Client-Id: <service-token-client-id>
CF-Access-Client-Secret: <service-token-client-secret>
Authorization: Bearer <AISTAR_AI_API_KEY>
```

`AISTAR_AI_API_KEY`가 서버에 설정되어 있으면 `Authorization: Bearer ...` 헤더가
필수입니다. 로컬 개발에서 이 값이 비어 있으면 API key 검사는 통과합니다.

## 스트리밍 호출

채팅 UI는 스트리밍 API를 우선 사용하세요.

```bash
curl -N https://ait.hanbin5.com/api/v1/ai/completions/stream \
  -H 'Content-Type: application/json' \
  -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" \
  -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" \
  -H "Authorization: Bearer $AISTAR_AI_API_KEY" \
  -d '{
    "prompt": "AI-star에서 로컬 추론 API를 쓰는 이유를 짧게 설명해줘.",
    "maxNewTokens": 256,
    "temperature": 0.7
  }'
```

응답은 Server-Sent Events(SSE)입니다.

```text
event: chunk
data: {"text":"로컬 추론 API는 "}

event: chunk
data: {"text":"개발 중 응답 지연과 비용을 줄입니다."}

event: done
data: [DONE]
```

클라이언트 처리 규칙:

- `event: chunk`의 `data.text`를 받은 순서대로 이어 붙입니다.
- `data: [DONE]`을 정상 완료 마커로 봅니다.
- `: ready`, `: waiting` 같은 SSE comment line은 무시해도 됩니다.
- `[DONE]` 전에 연결이 끊기면 불완전한 응답으로 처리합니다.
- `event: error` 또는 `data.error`가 오면 사용자에게 실패 상태를 보여줍니다.
- Cloudflare나 프록시가 HTML 오류 페이지를 반환할 수 있으므로, HTML 본문을 채팅
  메시지로 그대로 렌더링하지 않습니다.

브라우저에서 처리할 때는 `fetch()`의 `ReadableStream`을 읽으면서 빈 줄(`\n\n`) 단위로
SSE event를 나누면 됩니다.

## 일반 JSON 호출

한 번에 완성된 텍스트만 필요하면 non-streaming API를 사용합니다.

```bash
curl https://ait.hanbin5.com/api/v1/ai/completions \
  -H 'Content-Type: application/json' \
  -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" \
  -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" \
  -H "Authorization: Bearer $AISTAR_AI_API_KEY" \
  -d '{
    "prompt": "AI-star 백엔드에서 AIT AI를 호출하는 방법을 요약해줘.",
    "maxNewTokens": 256,
    "temperature": 0.7
  }'
```

예시 응답:

```json
{
  "id": "local-1778694997000",
  "model": "Qwen/Qwen3-VL-8B-Instruct-FP8",
  "text": "AIT AI는 Dashboard Adapter의 /api/v1/ai/completions 엔드포인트로 호출합니다...",
  "usage": {
    "output_tokens": 84
  }
}
```

## 요청 본문

가장 단순한 요청은 `prompt` 하나로 충분합니다.

```json
{
  "prompt": "오늘 작업 내용을 세 문장으로 정리해줘.",
  "maxNewTokens": 160,
  "temperature": 0.7
}
```

OpenAI-style `messages`도 사용할 수 있습니다.

```json
{
  "messages": [
    {
      "role": "system",
      "content": "너는 AI-star 개발팀을 돕는 간결한 어시스턴트야."
    },
    {
      "role": "user",
      "content": "로컬 LLM worker를 언제 켜야 하는지 알려줘."
    }
  ],
  "maxNewTokens": 160
}
```

지원 필드:

| 필드 | 설명 |
| --- | --- |
| `prompt` | 일반 텍스트 프롬프트입니다. `messages`나 `content`가 없으면 필수입니다. |
| `content` | `prompt`의 alias입니다. |
| `messages` | OpenAI-style chat message 배열입니다. `role`과 `content`를 사용합니다. |
| `model` | 선택 값입니다. worker의 기본 모델명이 응답에 사용됩니다. |
| `maxNewTokens` | 출력 token budget입니다. 기본값은 `512`, 서버 clamp 범위는 `1..4096`입니다. |
| `max_new_tokens` | 내부 worker 형식입니다. 클라이언트 API에서도 사용할 수 있습니다. |
| `temperature` | sampling temperature입니다. 기본값은 `0.8`입니다. |

`messages[].content`는 문자열 또는 content part 배열이 될 수 있습니다. 모델 wrapper는
텍스트, 이미지, 비디오 part를 정규화하지만, 일반 백엔드 연동은 텍스트 요청부터
붙이는 것을 권장합니다.

## 오류 처리

클라이언트에서 의미 있게 처리해야 하는 상태:

| 상태 | 의미 | 권장 처리 |
| --- | --- | --- |
| `400` | 요청 JSON 또는 필드가 잘못되었습니다. | 요청 본문을 로깅하고 사용자 입력을 다시 확인합니다. |
| `401` | API key 또는 Access token이 없거나 틀렸습니다. | 서버 설정의 secret과 헤더 주입 위치를 확인합니다. |
| `403` | admin 전용 Dashboard API를 일반 사용자가 호출했습니다. | 운영자 권한이 필요한 작업인지 확인합니다. |
| `502` | Dashboard가 worker에 연결하지 못했습니다. | worker 시작 상태와 로그를 확인합니다. |
| `503` | AIT 서버가 비활성 상태입니다. | admin이 Dashboard에서 `Activate`해야 합니다. |

응답 본문은 보통 다음 형식입니다.

```json
{
  "error": "server is inactive"
}
```

## Dashboard 사용법

사람이 접속하는 Dashboard는 개발자와 운영자가 worker 상태를 직접 확인하고 제어하는
화면입니다.

- 운영 Dashboard: `https://ait.hanbin5.com`
- 로컬 Dashboard: `http://127.0.0.1:8765`
- Swagger: `https://ait.hanbin5.com/swagger`

주요 버튼:

| 버튼 | 역할 |
| --- | --- |
| `Start` | `llm_server.py` worker 프로세스를 시작합니다. |
| `Stop` | worker와 vLLM child process group을 종료합니다. |
| `Send Test Prompt` | 현재 worker로 테스트 프롬프트를 보냅니다. |
| `Activate` | admin 전용입니다. 클라이언트 추론 요청을 허용합니다. |
| `Deactivate` | admin 전용입니다. 요청을 막고 worker를 중지합니다. |
| `Reload Logs` | admin 전용입니다. worker 로그를 다시 읽습니다. |

권한 모델:

- `AISTAR_AI_ADMIN_EMAILS`가 비어 있으면 로컬 개발 모드로 보고 대부분의 Dashboard
  동작을 허용합니다.
- 값이 설정되어 있으면 Cloudflare Access가 전달한
  `Cf-Access-Authenticated-User-Email` 헤더가 있는 사용자가 Dashboard user입니다.
- admin email로 등록된 사용자는 `Activate`, `Deactivate`, worker log, PID, PyTorch
  버전 같은 운영 정보를 볼 수 있습니다.
- JWT/cookie 안의 email claim은 디버깅 표시에는 쓰지만 admin 판정에는 쓰지 않습니다.

## 로컬 개발

가볍게 API 모양만 확인하려면 `tiny` backend를 쓰면 GPU와 vLLM 없이 빠르게 실행할 수
있습니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export AISTAR_AI_BACKEND=tiny
python dashboard.py
```

열리는 주소:

- Dashboard Adapter: `http://127.0.0.1:8765`
- Internal worker: `http://127.0.0.1:8101`

실제 Qwen/vLLM backend를 검증하려면 GPU와 모델 파일이 필요합니다.

```bash
python -m aistar_ai.validate_model --max-model-len 8192
```

원격 Hugging Face snapshot만 미리 받을 때:

```bash
python -m aistar_ai.validate_model --download-only
```

## Docker 실행

GPU host 운영은 Docker Compose 구성을 권장합니다.

필요한 것:

- Docker Compose
- NVIDIA driver
- NVIDIA Container Toolkit
- repo root의 `.env`
- `./models/Qwen3-VL-8B-Instruct-FP8` 로컬 모델 디렉터리 또는 원격 모델 다운로드 권한

```bash
install -m 600 deploy/env.example .env
$EDITOR .env
docker compose up -d --build
docker compose ps
docker compose logs -f dashboard
```

Docker 구성은 host의 `127.0.0.1:${AISTAR_AI_DASHBOARD_PORT:-8765}`만 publish합니다.
worker는 같은 컨테이너 안의 `127.0.0.1:8101`에 남아 있으므로 외부 클라이언트는 직접
접근할 수 없습니다.

GPU 매핑:

| 환경 변수 | 의미 |
| --- | --- |
| `AISTAR_AI_DOCKER_GPU` | Docker/NVIDIA에 노출할 host 물리 GPU 번호입니다. 기본 예시는 `1`입니다. |
| `AISTAR_AI_CONTAINER_CUDA_VISIBLE_DEVICES` | 컨테이너 내부 CUDA index입니다. GPU 하나만 노출하면 보통 `0`입니다. |

영구 데이터:

- `./models` -> `/app/models` read-only
- `./logs` -> `/app/logs`
- `aistar-runtime` Docker volume -> Dashboard state와 PID
- `huggingface-cache`, `vllm-cache` Docker volume -> 모델/cache 데이터

## 배포 개요

배포 구조는 GPU host에서 Dashboard container를 계속 실행하고, Cloudflare Tunnel이
`ait.hanbin5.com`을 host-local Dashboard port로 연결하는 방식입니다.

```yaml
tunnel: <TUNNEL_UUID>
credentials-file: /etc/cloudflared/<TUNNEL_UUID>.json

ingress:
  - hostname: ait.hanbin5.com
    service: http://127.0.0.1:8765

  - service: http_status:404
```

Cloudflare Access에서 Dashboard 사용자 email을 origin으로 넘기려면 tunnel 설정의
`originRequest.access.audTag`를 채워야 합니다. 자세한 systemd, Docker service,
Cloudflare Tunnel 설정은 [deploy/README.md](deploy/README.md)에 정리되어 있습니다.

## 주요 환경 변수

| 변수 | 설명 |
| --- | --- |
| `AISTAR_AI_API_KEY` | `/api/v1/ai/*`와 내부 worker 호출을 보호하는 bearer token입니다. |
| `AISTAR_AI_ALLOWED_ORIGINS` | CORS allowlist입니다. 비어 있으면 로컬 개발을 위해 `*`를 반환합니다. |
| `AISTAR_AI_ADMIN_EMAILS` | `Activate`/`Deactivate`와 admin 정보 조회를 허용할 email 목록입니다. |
| `AISTAR_AI_PUBLIC_WORKER_URL` | Dashboard에 표시할 별도 worker URL입니다. 선택 값입니다. |
| `AISTAR_AI_BACKEND` | `vllm` 또는 `tiny`입니다. 기본값은 `vllm`입니다. |
| `AISTAR_AI_MODEL` | 사용할 모델 이름 또는 로컬 경로입니다. |
| `AISTAR_AI_CUDA_VISIBLE_DEVICES` | host Python 실행 시 기본 CUDA device입니다. 기본값은 `1`입니다. |
| `AISTAR_AI_GPU_MEMORY_UTILIZATION` | vLLM GPU memory utilization입니다. 기본 예시는 `0.70`입니다. |
| `AISTAR_AI_MAX_MODEL_LEN` | vLLM context/KV cache 예약 길이입니다. 기본값은 `8192`입니다. |
| `AISTAR_AI_TENSOR_PARALLEL_SIZE` | vLLM tensor parallel size입니다. 기본값은 visible GPU 수입니다. |
| `AISTAR_AI_ENFORCE_EAGER` | `true`로 설정하면 vLLM eager mode를 강제합니다. |
| `AISTAR_AI_LOG_DIR` | worker 로그 디렉터리입니다. 기본값은 `./logs`입니다. |
| `AISTAR_AI_STATE_DIR` | Dashboard state/PID 기본 디렉터리입니다. |
| `AISTAR_AI_STATE_FILE` | active/inactive 상태 파일 경로입니다. |
| `AISTAR_AI_PID_FILE` | worker PID 파일 경로입니다. |

`.env`는 git에 커밋하지 않습니다. 예시는 [deploy/env.example](deploy/env.example)을
사용하세요.

## 모델 런타임

기본 모델은 `Qwen/Qwen3-VL-8B-Instruct-FP8`입니다. repo 안에
`models/Qwen3-VL-8B-Instruct-FP8/`가 있으면 로컬 checkpoint를 먼저 사용합니다.

현재 로컬 모델 디렉터리 기준:

- architecture: `Qwen3VLForConditionalGeneration`
- model type: `qwen3_vl`
- quantization: `fp8`
- text hidden layers: `36`
- text hidden size: `4096`
- max position embeddings: `262144`
- vision depth: `27`
- local model directory size: 약 `9.9G`

`tiny` backend는 실제 답변 품질용 모델이 아니라 개발 smoke test용입니다. 서버 시작,
스트리밍, Dashboard 버튼, API 연동 흐름을 빠르게 검증할 때만 사용하세요.

## 내부 Worker API

worker API는 host-local 디버깅 용도입니다. 외부 클라이언트 연동에는 사용하지 마세요.

```bash
curl http://127.0.0.1:8101/health \
  -H "Authorization: Bearer $AISTAR_AI_API_KEY"
```

```bash
curl http://127.0.0.1:8101/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $AISTAR_AI_API_KEY" \
  -d '{"prompt":"AIT local server test","max_new_tokens":120}'
```

```bash
curl -N http://127.0.0.1:8101/v1/chat/completions/stream \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $AISTAR_AI_API_KEY" \
  -d '{"prompt":"AIT local server test","stream":true}'
```

## 테스트

```bash
python -m unittest discover -s tests
```

테스트는 process group 종료, stale PID 보호, Dashboard 접근 제어, 요청 정규화,
스트리밍 proxy, worker SSE 응답을 확인합니다.

## 저장소 구조

| 경로 | 역할 |
| --- | --- |
| `dashboard.py` | Dashboard Adapter, 정적 UI serving, process lifecycle, API proxy입니다. |
| `llm_server.py` | 로컬 LLM worker HTTP 서버입니다. JSON과 SSE 응답을 제공합니다. |
| `aistar_ai/model.py` | Qwen3-VL FP8 vLLM wrapper와 TinyTorch 개발 backend입니다. |
| `aistar_ai/http_security.py` | bearer token 인증과 CORS origin 처리를 담당합니다. |
| `aistar_ai/runtime.py` | 기본 모델 경로와 CUDA visible device 설정을 담당합니다. |
| `aistar_ai/openapi.py` | `/openapi.json`에 제공되는 OpenAPI spec입니다. |
| `aistar_ai/validate_model.py` | 모델 다운로드/로드 smoke test helper입니다. |
| `dashboard_ui/` | Dashboard HTML/CSS/JS와 Swagger UI page입니다. |
| `deploy/` | Docker/systemd/cloudflared 배포 예시와 운영 안내입니다. |
| `tests/` | 회귀 테스트입니다. |
| `models/` | 로컬 checkpoint 위치입니다. git/docker build context에서는 제외됩니다. |
| `logs/`, `.dashboard_state.json`, `.phase2_store.json` | 로컬 실행 중 생기는 runtime 데이터입니다. git에 커밋하지 않습니다. |
