# AIT Cloudflare Tunnel Deployment

이 대시보드는 정적 사이트가 아니라 GPU worker를 켜고 끄는 Python 프로세스입니다.
Cloudflare Pages에 올리는 방식이 아니라, 이 서버에서 대시보드를 계속 실행하고
Cloudflare Tunnel로 도메인을 연결합니다.

## 호스트명

- `ait.hanbin5.com`: 대시보드

대시보드 테스트 프롬프트와 backend-facing AI adapter API 모두 이 hostname 하나로
처리합니다. dashboard가 내부 worker로 프록시하므로 worker 포트 `8101`은 localhost에만
두는 구성이 기본입니다.

## 1. cloudflared 설치

Ubuntu에서는 Cloudflare APT 저장소를 쓰는 방식이 가장 관리하기 쉽습니다.

```bash
sudo mkdir -p --mode=0755 /usr/share/keyrings
curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg \
  | sudo tee /usr/share/keyrings/cloudflare-main.gpg >/dev/null
echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main" \
  | sudo tee /etc/apt/sources.list.d/cloudflared.list
sudo apt-get update
sudo apt-get install cloudflared
```

## 2. Dashboard Docker 서비스

운영 서버는 Docker Compose로 띄우는 방식을 권장합니다. dashboard와 worker는 같은
컨테이너 안에서 실행되고, dashboard만 host `127.0.0.1:8765`로 공개됩니다. worker
포트 `8101`은 컨테이너 내부 localhost에만 둡니다.

repo-root `.env` 파일에 도메인/secret을 둡니다. 이 파일은 `.gitignore`에 들어 있어
커밋되지 않습니다.

```bash
install -m 600 deploy/env.example .env
$EDITOR .env
```

API key는 길게 생성합니다.

```bash
python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(48))
PY
```

GPU 설정:

- `AISTAR_AI_DOCKER_GPU`: host의 물리 GPU 번호입니다. 기본 예시는 `1`입니다.
- `AISTAR_AI_CONTAINER_CUDA_VISIBLE_DEVICES`: 컨테이너 내부 CUDA 번호입니다. GPU 하나만
  노출하면 보통 `0`입니다.

컨테이너를 직접 실행:

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f dashboard
```

systemd로 등록:

```bash
sudo install -m 644 deploy/systemd/aistar-ai-dashboard-docker.service /etc/systemd/system/aistar-ai-dashboard.service
sudo systemctl daemon-reload
sudo systemctl enable --now aistar-ai-dashboard
sudo systemctl status aistar-ai-dashboard
```

`.env`나 이미지를 수정한 뒤에는 다시 빌드하고 서비스를 재시작합니다.

```bash
docker compose build
sudo systemctl restart aistar-ai-dashboard
```

로컬 확인:

```bash
curl http://127.0.0.1:8765/api/status
```

## 2-legacy. Dashboard host Python 서비스

repo-root `.env` 파일에 도메인/secret을 둡니다. 이 파일은 `.gitignore`에 들어 있어
커밋되지 않습니다.

```bash
install -m 600 deploy/env.example .env
$EDITOR .env
```

API key는 길게 생성합니다.

```bash
python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(48))
PY
```

`AISTAR_AI_ADMIN_EMAILS`에는 dashboard active/inactive 전환을 허용할 관리자 이메일을
넣습니다. worker 시작/중지는 모든 Access 사용자가 할 수 있습니다. 이 값은 Cloudflare
Access 로그인 후 origin으로 전달되는 `Cf-Access-Authenticated-User-Email` 헤더와
비교됩니다. JWT/cookie의 email claim은 서명 검증 없이 admin 판정에 쓰지 않습니다.
일반 사용자는 Cloudflare 계정을 만들 필요가 없고, Access의 email OTP 또는 연결한
IdP로 로그인하면 됩니다.

대시보드를 systemd로 등록합니다.

```bash
sudo install -m 644 deploy/systemd/aistar-ai-dashboard.service /etc/systemd/system/aistar-ai-dashboard.service
sudo systemctl daemon-reload
sudo systemctl enable --now aistar-ai-dashboard
sudo systemctl status aistar-ai-dashboard
```

`.env`를 수정한 뒤에는 dashboard 서비스를 재시작합니다.

```bash
sudo systemctl restart aistar-ai-dashboard
```

로컬 확인:

```bash
curl http://127.0.0.1:8765/api/status
```

Backend-facing AI adapter API 문서는 dashboard 프로세스가 같이 제공합니다.

- Local Swagger: `http://127.0.0.1:8765/swagger`
- Tunnel Swagger: `https://ait.hanbin5.com/swagger`
- OpenAPI JSON: `/openapi.json`

## 3. Tunnel 생성과 DNS 연결

Cloudflare 로그인 후 tunnel을 만들고, dashboard hostname을 연결합니다.

```bash
cloudflared tunnel login
cloudflared tunnel create aistar-ai
cloudflared tunnel list
cloudflared tunnel route dns aistar-ai ait.hanbin5.com
```

`cloudflared tunnel create` 출력에 나온 `<TUNNEL_UUID>.json` credential 파일을
`/etc/cloudflared`로 옮기고, tunnel 설정을 설치합니다.

```bash
sudo mkdir -p /etc/cloudflared
sudo install -m 600 ~/.cloudflared/<TUNNEL_UUID>.json /etc/cloudflared/<TUNNEL_UUID>.json
sudo install -m 600 deploy/cloudflared/config.yml /etc/cloudflared/config.yml
sudoedit /etc/cloudflared/config.yml
```

`Activate`/`Deactivate`, worker log, identity debug를 admin에게만 보이게 하려면
origin이 Cloudflare Access 사용자 identity를 받아야 합니다. Access application의
**Audience (AUD) tag**를 찾아 `/etc/cloudflared/config.yml`의 해당 hostname rule에
추가합니다.

```yaml
ingress:
  - hostname: ait.hanbin5.com
    service: http://127.0.0.1:8765
    originRequest:
      access:
        required: true
        teamName: hanbin5
        audTag:
          - <ACCESS_APP_AUD_TAG>

  - service: http_status:404
```

AUD tag 위치: Zero Trust dashboard → Access → Applications → `ait.hanbin5.com`
application → Overview/Settings의 Audience (AUD) tag.

서비스로 실행합니다.

```bash
sudo install -m 644 deploy/systemd/cloudflared.service /etc/systemd/system/cloudflared.service
sudo systemctl daemon-reload
sudo systemctl enable --now cloudflared
sudo systemctl status cloudflared
```

## 4. Cloudflare Access

Cloudflare Zero Trust에서 Access application을 추가합니다.

- `ait.hanbin5.com`: 허용한 개발자 이메일/그룹만 접근
- backend 서버/개발환경: 같은 `ait.hanbin5.com` Access application에 Service Token
  정책 추가

대시보드 안의 admin 권한은 Cloudflare Access policy와 별개입니다. Access policy는
누가 사이트에 들어올 수 있는지 결정하고, `AISTAR_AI_ADMIN_EMAILS`는 들어온 사용자 중
누가 active/inactive 전환을 할 수 있는지 결정합니다. 일반 사용자도 worker start/stop,
테스트 프롬프트를 사용할 수 있습니다. Worker URL, PID, PyTorch 버전, worker log,
identity debug는 admin에게만 보입니다. admin 판정은 Cloudflare가 origin에 전달하는
`Cf-Access-Authenticated-User-Email` header만 신뢰합니다.

Backend client는 Cloudflare Access Service Token과 `AISTAR_AI_API_KEY`를 모두
보내야 합니다.

```bash
curl -N https://ait.hanbin5.com/api/v1/ai/completions/stream \
  -H 'Content-Type: application/json' \
  -H "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID" \
  -H "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET" \
  -H "Authorization: Bearer $AISTAR_AI_API_KEY" \
  -d '{"prompt":"AIT tunnel test","maxNewTokens":120}'
```

## 5. 운영 확인

```bash
systemctl status aistar-ai-dashboard cloudflared
journalctl -u aistar-ai-dashboard -f
journalctl -u cloudflared -f
```

Cloudflare 쪽 DNS record는 tunnel이 내려가도 남아 있습니다. tunnel이 멈춘 상태에서
도메인에 접속하면 Cloudflare 오류가 보일 수 있으므로, 먼저 `cloudflared` 서비스
상태를 확인합니다.
