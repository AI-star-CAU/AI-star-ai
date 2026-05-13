# AI-star-ai

AI-star의 로컬 개발용 AI 서버입니다. `AI-star-fe`, `AI-star-be`와 분리된
독립 저장소로 두고, 개발할 때만 대시보드에서 PyTorch 워커를 잠깐 켜는 구조입니다.

## 구성

- `dashboard.py`: 로컬 대시보드. 워커 시작/중지, 상태 확인, 테스트 프롬프트 실행
- `llm_server.py`: PyTorch 기반 LLM 워커. JSON 응답과 SSE 스트리밍 제공
- `aistar_ai/model.py`: 개발용 TinyTorch 모델
- `requirements.txt`: Python 의존성. 현재는 `torch`만 사용

서버 프레임워크는 일부러 추가하지 않았습니다. HTTP 서버, SSE, 프로세스 제어는
Python 표준 라이브러리로 처리합니다.

## 설치

```bash
cd AI-star-ai
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 대시보드 실행

```bash
python dashboard.py
```

- Dashboard: http://127.0.0.1:8765
- AI worker: http://127.0.0.1:8101

대시보드에서 `Start`를 누르면 `llm_server.py`가 별도 프로세스로 뜹니다.
개발이 끝나면 `Stop`으로 워커만 종료하면 됩니다.

## API

### Health

```bash
curl http://127.0.0.1:8101/health
```

### Non-streaming completion

```bash
curl http://127.0.0.1:8101/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"AI-star local server test","max_new_tokens":120}'
```

### SSE streaming completion

```bash
curl -N http://127.0.0.1:8101/v1/chat/completions/stream \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"AI-star local server test","stream":true}'
```

요청 바디는 아래 형태를 지원합니다.

```json
{
  "model": "tiny-torch-dev-llm",
  "prompt": "message text",
  "max_new_tokens": 160,
  "temperature": 0.8,
  "stream": true
}
```

OpenAI 스타일의 `messages` 배열도 받을 수 있습니다.

```json
{
  "messages": [
    {"role": "system", "content": "You are a local dev model."},
    {"role": "user", "content": "hello"}
  ]
}
```

## 백엔드 연동 메모

BE에서 붙일 때는 `http://127.0.0.1:8101/v1/chat/completions/stream`을 호출하고,
SSE의 `data: {"text":"..."}` 값을 기존 채팅 스트림 chunk로 넘기면 됩니다.

이 모델은 실제 답변 품질용이 아니라 로컬 개발용입니다. 추후 같은 API 모양을
유지하면서 실제 체크포인트 로딩 코드로 교체하면 됩니다.
