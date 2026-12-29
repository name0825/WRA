# WRA (Web Redesigner AI)

기존 HTML 사이트를 분석해 디자인을 새로 짜고, LLM으로 HTML을 생성·검증·평가하는 파이프라인입니다. 원본 HTML에서 콘텐츠와 구조를 뽑아 FeatureModel을 만들고, 이를 DesignSpec으로 바꾼 뒤 최종 HTML을 생성합니다. 생성된 페이지는 Playwright로 여러 뷰포트에서 렌더링해 평가하고, 설정한 회차 수나 점수 정체 조건에 도달할 때까지 회차를 반복합니다. HTML 없이 마크다운·텍스트·YAML 브리프만 있으면 사이트를 새로 작성합니다.

## 파이프라인

```
input/  (HTML + assets/  또는  브리프 .md/.txt/.yaml)
  │
  ├─ 입력 탐색 ............ input.mode: entry | pages | site
  ├─ 분석기 (LLM) ......... HTML → FeatureModel
  ├─ 미디어 비전 (LLM, 선택) 이미지 판독, 원본 페이지 스크린샷
  │    └ HTML이 없고 브리프만 있으면: 작성기(creator, LLM)가 사이트 구성을 작성
  ▼
디자이너 (LLM) ........... FeatureModel → DesignSpec
  ▼
생성기 (LLM) ............. DesignSpec → HTML 문서
  ├─ HTML 검증 ............ validator/ 의 구조·사실·언어 검사와 자동 보정(repair)
  ▼
브라우저 평가 (Playwright) desktop / tablet / mobile 렌더링, 스크린샷 (browser.enabled)
  ▼
평가기 (LLM) ............. 항목별 점수와 요약
  ▼
회차 반복 ................ pipeline.max_iterations, pipeline.termination
  │    2회차부터 직전 채택본을 refine/edit/redesign 중 한 경로로 수정 (pipeline.revision.mode)
  ▼
output/run_<timestamp>/<slug>.html
```

## 요구 사항

| 항목 | 내용 |
|---|---|
| Python | 3.12 이상 (`requires-python >=3.12`) |
| LLM 서버 | Ollama 호환 서버. `config/models.yaml`의 `ollama.base_url`로 지정 (기본 `http://localhost:11434`). exo 서버도 사용할 수 있다 |
| 모델 | `config/models.yaml`의 `models` 풀에 지정한 모델이 서버에 있어야 한다 |
| 브라우저 | `browser.enabled: true`일 때 Playwright Chromium 필요 |
| 미디어 비전 | `vision` 역할 모델은 이미지를 읽을 수 있는 멀티모달 모델이어야 한다 |

## 설치

저장소 루트에서 가상환경을 만들고 패키지를 설치합니다.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[test]"           # 테스트가 필요 없으면 ".[test]" 대신 "."
playwright install chromium        # browser.enabled를 켤 때만 필요
```

설정 파일은 예시 파일을 복사해 만듭니다. `config/config.yaml`과 `config/models.yaml`은 git에 추적되지 않는 사용자별 파일이고, `config/frameworks.yaml`은 추적되는 프레임워크 CDN 목록입니다.

```bash
cp config/config.yaml.sample config/config.yaml
cp config/models.yaml.sample config/models.yaml
```

두 파일이 없으면 `Config file not found: ... Copy ... .sample ...` 오류로 중단합니다.

## 빠른 시작

```bash
# 1. 재디자인할 HTML을 input/ 에 둔다 (예: input/index.html)
# 2. 저장소 루트에서 실행한다 (config/, prompts/, input/, output/ 경로는 현재 디렉터리 기준)
redesign
# 3. output/run_YYYYMMDD_HHMMSS/ 에서 결과를 확인하거나 뷰어로 연다
show-pages        # http://localhost:5002 (viewer.port 기본값)
```

## CLI

| 명령 | 엔트리포인트 | 설명 |
|---|---|---|
| `redesign` | `wra.cli:main` | `input/`을 처리하는 전체 파이프라인 실행 |
| `show-pages` | `wra.viewer.server:main` | 결과 뷰어와 어드민 콘솔 실행 |
| `admin-console` | `wra.viewer.server:main` | `show-pages`와 같은 진입점의 별칭 |

`redesign`과 `show-pages`는 명령줄 인자를 파싱하지 않습니다. 인자를 붙여도 무시되고 그대로 실행됩니다(`redesign --help`도 도움말이 아니라 파이프라인 실행입니다). 동작은 아래 설정 파일로 바꿉니다.

## 설정

설정은 세 파일에 나뉘어 있습니다. 최상위 키는 한 파일에만 있어야 합니다.

| 파일 | 추적 여부 | 담긴 최상위 키 |
|---|---|---|
| `config/config.yaml` | 사용자별 (`.sample` 복사) | `input`, `creator`, `design`, `content`, `browser`, `pipeline`, `recovery`, `logging`, `viewer` |
| `config/models.yaml` | 사용자별 (`.sample` 복사) | `ollama`, `models` |
| `config/frameworks.yaml` | git 추적 | `frameworks` (CSS/JS 프레임워크 CDN 목록과 SHA-256) |

기본값은 `config.yaml.sample` / `models.yaml.sample`에 적힌 값입니다.

| 바꾸고 싶은 동작 | 설정 키 | 샘플 기본값 |
|---|---|---|
| 입력 폴더 | `input.directory` | `"input"` |
| 처리 범위 | `input.mode` | `"entry"` (`entry` / `pages` / `site`) |
| 진입 페이지 지정 | `input.entry` | `null` (자동 선택) |
| 콘텐츠 자유도 | `content.freedom` | `"low"` |
| 최대 회차 | `pipeline.max_iterations` | `4` |
| 브라우저 평가 | `browser.enabled` | `false` |
| 미디어 비전 | `input.vision.enabled` | `true` |
| 샘플링 시드 | `ollama.seed` | `"random"` (정수, `"random"`, `null` 중 선택) |
| 뷰어 포트 | `viewer.port` | `5002` |

### 콘텐츠 자유도 (`content.freedom`)

원본 콘텐츠를 얼마나 벗어날 수 있는지 정합니다. 값은 `low`, `medium`, `high`, `ultra`, `madmax` 중 하나입니다.

| 값 | 의미 |
|---|---|
| `low` | 원본 콘텐츠를 그대로 유지 |
| `medium` | 사소한 추가·삭제·문구 변경만 허용, 의미는 보존 |
| `high` | 원본 기준으로 다시 쓰기·삭제·추가 허용 |
| `ultra` | 자유 작성. 원본 콘텐츠는 참고 자료 |
| `madmax` | 주제에 맞게 처음부터 작성. 정체성과 사실 기록만 고정 |

`low`와 `medium`은 채워진 콘텐츠 묶음을 모두 배치해야 합니다. 날짜·숫자·이름과 그 짝은 모든 단계에서 정확해야 합니다. 브리프 모드(HTML 없이 브리프만 있는 입력)에서는 `madmax`로 강제됩니다. 여러 페이지 사이트 재구성(SitePlanner)은 `madmax`이면서 `input.mode`가 `entry`가 아닐 때만 실행됩니다.

### 모델 설정 (`config/models.yaml`)

`ollama` 블록에는 서버 주소와 공통 샘플링 옵션을 둡니다. 샘플에 있는 키는 `base_url`, `keep_alive`(`"30m"`), `temperature`(`0.7`), `seed`(`"random"`)이고, 그 밖에 `num_predict`, `top_p`, `top_k`, `min_p`, `repeat_penalty`, `repeat_last_n`, `presence_penalty`, `frequency_penalty`, `stop`, `num_gpu`, `num_thread`, `num_batch` 등 Ollama 옵션을 같은 블록에 쓸 수 있습니다. 값이 `null`이면 서버 기본값을 씁니다. 일부 서버(exo 등)는 일부 옵션을 무시할 수 있습니다.

`models` 블록은 역할(role)별 모델 풀입니다. 각 항목은 모델 이름 문자열 또는 `{name, think, timeout}` 객체이고, `timeout`을 생략하면 900초입니다.

| 역할 키 | 용도 |
|---|---|
| `analyzer` | HTML → FeatureModel |
| `designer` | FeatureModel → DesignSpec |
| `generator` | DesignSpec → HTML |
| `refiner` | 최고 결과의 국소 수정 |
| `evaluator` | 페이지 점수 평가 |
| `vision` | 원본 이미지와 스크린샷 판독 |
| `creator` | 브리프로 사이트 작성 |

단일 모델 모드는 `models.single.enabled: true`로 켭니다. 그러면 모든 역할이 `models.single.name` 모델 하나를 쓰고 역할별 풀은 무시됩니다. `models.single.num_ctx`는 컨텍스트 창을 고정하며, 이 모드에서는 그 모델이 비전 모델을 겸하므로 멀티모달이어야 합니다. 모델 항목이나 `models.single`에 적은 옵션은 `models.single.role_options.<역할>`로 역할별 덮어쓰기가 가능합니다. 우선순위는 `ollama` < 모델 항목 < `models.single.role_options` < 각 단계가 요청마다 지정하는 값입니다.

### 주요 설정 (`config/config.yaml`)

| 블록 | 키 | 설명 |
|---|---|---|
| `input` | `directory`, `mode`, `entry`, `asset_directory` | 입력 위치, 처리 범위, 진입 페이지, 에셋 폴더(`assets`) |
| `input` | `max_css_bytes`, `max_js_bytes` | 스타일·스크립트 요약을 위해 읽을 원본 CSS/JS 상한 (원문은 모델에 보내지 않음) |
| `input` | `augment_rendered_dom`, `augment_min_text_chars` | 정적 본문이 `augment_min_text_chars`(`200`)자 미만이고 스크립트가 있는 페이지를 한 번 렌더해, 스크립트가 만든 텍스트·미디어를 기존 값을 바꾸지 않고 덧붙임. Playwright 필요 |
| `input.vision` | `enabled`, `min_bytes`, `min_dimension`, `max_images`, `screenshot`, `reveal_animations`, `concurrency`, `cache_directory` | 이미지 판독과 원본 스크린샷. 캐시는 파일 내용 기준 (`.cache/vision`) |
| `creator` | `max_pages` | 브리프 모드에서 만들 최대 페이지 수 (`4`) |
| `design` | `mode` | 디자인 모드 (`"auto"`) |
| `browser` | `enabled`, `timeout_ms`, `screenshot`, `viewports` | Playwright 평가. 샘플 뷰포트는 desktop 1440×900, tablet 768×1024, mobile 390×844, wide 1920×1080 |
| `browser` | `evaluation_max_pixels` | 평가 스크린샷의 최대 픽셀 수 (`src/wra/browser/models.py`에서 읽음). 기본값 `30000000`, 엔드포인트가 413으로 용량 초과를 응답하면 이미지를 절반으로 줄여 재시도함 |
| `pipeline` | `max_iterations`, `evaluation_threshold`, `termination.enabled`, `termination.patience` | 회차 상한(`4`), 목표 점수(`8.0`), 최고점이 `patience`(`3`)회 갱신되지 않으면 페이지 종료 |
| `pipeline.revision` | `mode`(`auto`), `redesign_after_stalls`, `weakest_dimensions`, `lock_tokens`(`false`) | 2회차부터 직전 채택본을 수정하는 경로. `refine`은 HTML 국소 수정, `edit`은 설계 수정 후 이전 HTML 부분 수정, `redesign`은 설계·HTML 재생성, `auto`는 약점·정체·후퇴에 따라 고름. 고정 모드의 예외는 refine 실패 시 redesign, edit 컨텍스트 초과 시 redesign(`route.json`의 `fallback`). 옛 `pipeline.refine`은 오류로 거부됨: `enabled: true` → `mode: auto`(또는 `refine`), `enabled: false` → `mode: redesign`. `lock_tokens: true`면 `redesign`에서 직전 채택본의 색·서체를 고정하고 구조 축 하나(structure/density/emphasis)만 바꾸며, 색·서체·대비 결함이 남아 있으면 고정하지 않음 |
| `pipeline.output` | `save_mode` | 저장 범위 (`"all"` 또는 `"best"`) |
| `recovery` | `max_retries`, `initial_num_ctx`, `initial_ceiling_num_ctx`, `max_num_ctx`, `growth_power`, `*_output_headroom_tokens` | 응답이 잘리거나 형식이 틀릴 때의 재시도와 컨텍스트 창 확장 정책 |
| `logging` | `level`, `console_level`, `directory` | 로그 수준과 저장 폴더 (`log`) |
| `viewer` | `host`, `port`, `debug`, `output_root`, `score_high_threshold`, `score_mid_threshold`, `admin.*` | 뷰어와 어드민 설정 (아래 참고) |

## 입력 레이아웃

```
input/
├── index.html        # 진입 페이지 (entry 모드에서 처리)
├── about.html        # pages / site 모드에서 함께 처리
├── assets/           # CSS, JS, 이미지, 폰트 (input.asset_directory)
└── brief.md          # HTML이 하나도 없을 때만 쓰는 브리프 (.md .txt .yaml .yml)
```

- 진입 페이지 선택 순서: `input.entry` 지정값 → `index.html` → `index.htm` → `input.html` → 가장 큰 HTML 파일.
- `_` 또는 `.`으로 시작하는 파일과 폴더, 그리고 `.git`, `node_modules`, `__pycache__`, `.cache`, `.idea`, `.vscode`는 무시합니다.

| `input.mode` | 동작 |
|---|---|
| `entry` | 진입 페이지 한 장만 재디자인 |
| `pages` | HTML 파일을 각각 독립적으로 재디자인 |
| `site` | HTML 파일 전부를 재디자인하고 사이트 컨텍스트를 공유 |

HTML 없이 `.md`, `.txt`, `.yaml`, `.yml` 브리프만 있으면 작성기(creator) 모드로 동작해 `creator.max_pages`까지 페이지를 새로 만듭니다.

## 출력 레이아웃

실행마다 `output/run_YYYYMMDD_HHMMSS/` 폴더가 생깁니다.

```
output/run_YYYYMMDD_HHMMSS/
├── config.json              # 실행 시점 설정 스냅샷 (비밀번호 제외) + resolved_seed
├── result.json              # 실행 결과 기록
├── <slug>.html              # 페이지별 최종 HTML
├── data/
│   ├── brief.json           # 브리프 모드: 작성 계획
│   └── <slug>/
│       ├── features.json    # FeatureModel
│       ├── original.html    # 원본 HTML (재디자인 모드)
│       ├── source.png       # 원본 페이지 스크린샷
│       ├── created.json     # 브리프 모드: 작성된 페이지 정의
│       └── sources.json     # site 모드: 공유 소스 목록
└── iterations/
    └── iter<N>/             # N회차
        ├── <slug>.html      # 그 회차의 HTML
        └── data/<slug>/
            ├── design.json      # DesignSpec
            ├── validation.json  # HTML 검증 결과
            ├── evaluation.json  # LLM 평가 점수
            ├── browser.json     # 브라우저 평가 결과
            ├── route.json       # 회차 경로, 기준 회차, 선택 이유, fallback
            └── floor.json       # 입력 품질 하한 판정
```

멀티페이지 실행의 확정본은 `result.json`의 페이지별 `publication`이 가리키는 `data/.published/`에 저장됩니다. 결과 뷰어와 브라우저 품질 측정 스크립트는 이 매니페스트를 읽습니다. 실행 폴더 바로 아래의 HTML은 직접 열 수 있는 호환용 사본입니다.

그 밖의 경로는 모두 현재 디렉터리 기준 상대 경로입니다.

| 경로 | 내용 |
|---|---|
| `log/` | 로그 파일 (`logging.directory`) |
| `.cache/vision` | 이미지 판독 캐시 (같은 입력이면 비전 호출 생략) |
| `.cache/frameworks` | 프레임워크 CDN 캐시 (`scripts/prefetch_frameworks.py`로 미리 받기) |
| `.cache/http` | HTTP 캐시 |

## 뷰어와 어드민 콘솔

```bash
show-pages        # 또는 admin-console
```

시작 시 `http://localhost:<viewer.port>`를 출력하고, 어드민이 켜져 있으면 `/admin` 주소도 출력합니다.

결과 뷰어 (`/`):

| 경로 | 내용 |
|---|---|
| `/` | `viewer.output_root`(기본 `output`)의 실행 목록 |
| `/run/<run_id>` | 실행 상세 (페이지별 최종 결과) |
| `/run/<run_id>/iteration/<n>` | 회차별 결과 |
| `/run/<run_id>/features` | FeatureModel |
| `/raw/...`, `/json/...` | 최종·원본·회차 HTML과 JSON 산출물 |

어드민 콘솔 (`/admin`, `viewer.admin.enabled`가 `true`일 때):

| 경로 | 기능 |
|---|---|
| `/admin/login`, `/admin/logout` | 로그인 (비밀번호가 설정된 경우) |
| `/admin/process`, `/admin/process/start`, `/admin/process/stop` | 파이프라인 실행과 중지 (`allow_run`) |
| `/admin/logs`, `/admin/logs/<name>` | 로그 열람과 내려받기 |
| `/admin/input` | 입력 폴더 보기, 편집, 업로드, 삭제 (`allow_input_edit`) |
| `/admin/config` | `config/*.yaml` 보기와 편집 (`allow_config_edit`) |
| `/admin/security` | 보안 상태 |

`viewer.admin` 설정 (샘플 기본값):

| 키 | 기본값 | 설명 |
|---|---|---|
| `enabled` | `true` | 어드민 콘솔 사용 여부 |
| `password` | `null` | 비밀번호. 비우면 로그인 없이 루프백(127.0.0.1)에서만 열린다 |
| `session_hours` | `12` | 로그인 세션 유지 시간 |
| `allow_config_edit` / `allow_run` / `allow_input_edit` | `false` | 설정 편집, 실행, 입력 편집 허용 여부 |
| `log_tail_lines` | `500` | 로그·실행 출력 화면에 보여 줄 마지막 줄 수 |
| `run_command` | `[]` | 실행 버튼이 띄울 명령. 비우면 현재 파이썬으로 `-m wra.cli` 실행 |

비밀번호는 환경 변수 `WRA_ADMIN_PASSWORD`가 설정 파일 값보다 우선합니다. 설정 파일에 비밀번호를 두지 않고 환경 변수를 쓰는 것을 권장합니다.

```bash
WRA_ADMIN_PASSWORD='<비밀번호>' show-pages      # POSIX 셸
```

`viewer.host`를 `0.0.0.0` 같은 외부 인터페이스로 바꾸면 같은 네트워크의 다른 기기에서 접근할 수 있습니다. 이때는 어드민 비밀번호를 반드시 설정합니다. 서버는 Host 헤더를 검사해 DNS 리바인딩을 막습니다. `viewer.debug`는 `false`로 둡니다. 디버그 모드는 예외 발생 시 대화형 파이썬 콘솔을 노출합니다.

## 테스트

테스트 의존성은 `.[test]` extra로 설치합니다. 저장소 루트에서 실행합니다.

```bash
pytest                          # 전체
pytest tests/test_adherence.py  # 파일 단위
```

`tests/`에는 `test_*.py` 파일이 93개 있습니다. 공통 헬퍼는 `tests/support.py`에 있습니다.

## 저장소 구조

| 경로 | 내용 |
|---|---|
| `src/wra/` | 패키지 본체 (아래 표) |
| `config/` | 설정 파일 (`*.sample` 원본 포함) |
| `prompts/` | 역할별 프롬프트 디렉터리 (`analyzer`, `creator`, `designer`, `evaluator`, `generator`, `refiner`) |
| `scripts/` | 벤치마크와 유틸리티 스크립트 |
| `benchmarks/` | 벤치마크 샘플과 실험 기록 (`benchmarks/README.md` 참고) |
| `tests/` | 테스트 |
| `input/`, `output/`, `log/` | 실행 입력, 결과, 로그 |

`src/wra/` 하위 패키지:

| 패키지 | 역할 |
|---|---|
| `core/` | 설정 모델, 입력 탐색, 준비 단계, 회차 엔진, 결과 저장 |
| `analyzer/` | HTML 분석, 에셋 추출, 비전 판독 |
| `designer/` | 디자인 계획, DesignSpec 스키마 |
| `generator/` | HTML 생성과 자동 보정(repair) 모듈 |
| `validator/` | HTML 구조·사실·언어 검증 |
| `browser/` | Playwright 렌더링과 브라우저 평가 |
| `evaluator/` | LLM 평가 |
| `creator/`, `refiner/` | 브리프로 사이트 작성, 최고 결과의 국소 수정 |
| `llm/` | Ollama 클라이언트, 모델 선택, 응답 복구 |
| `viewer/` | 결과 뷰어, 어드민 콘솔, 설정 편집 |
| `utils/` | 공용 유틸리티 |
