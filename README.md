# WRA (Web Redesigner AI)

기존 HTML 사이트를 분석해 디자인을 새로 짜고, LLM으로 HTML을 생성·검증·평가하는 파이프라인입니다. 원본 HTML에서 콘텐츠와 구조를 뽑아 FeatureModel을 만들고, 이를 DesignSpec으로 바꾼 뒤 최종 HTML을 생성합니다. 생성된 페이지는 Playwright로 여러 뷰포트에서 렌더링해 평가하고, 점수가 충분하거나 개선이 멈출 때까지 회차를 반복합니다. 원본 HTML 대신 마크다운·텍스트·YAML 브리프만 있으면 사이트를 새로 작성합니다.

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
  ├─ HTML 검증 ............ 구조·사실·언어 등 검사, 자동 보정(repair) 모듈
  ▼
브라우저 평가 (Playwright) desktop / tablet / mobile 렌더링, 스크린샷
  ▼
평가기 (LLM) ............. 항목별 점수와 요약
  ▼
회차 반복 ................ pipeline.max_iterations, termination.patience
  │    2회차부터 refine: 최고 결과를 국소 수정 (refine.enabled)
  ▼
output/run_<timestamp>/<slug>.html
```

## 요구 사항

| 항목 | 내용 |
|---|---|
| Python | 3.12 이상 (`requires-python >=3.12`) |
| LLM 서버 | Ollama 호환 서버. `ollama.base_url`로 지정. exo 서버도 사용 가능 (base_url 경로가 `/ollama`로 끝나면 exo로 판정해 상태를 조회) |
| 모델 | `config/models.yaml`에 지정한 모델이 서버에 있어야 한다. 시작 시 확인하며 없으면 중단한다 |
| 브라우저 | `browser.enabled: true`일 때 Playwright Chromium 필요 |
| 미디어 비전 | 비전 모델은 이미지를 읽을 수 있는 멀티모달 모델이어야 한다 |

## 설치

저장소 루트에서 가상환경을 만들고 패키지를 설치합니다.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[test]"           # 테스트가 필요 없으면 ".[test]" 대신 "."
playwright install chromium
```

설정 파일은 예시 파일을 복사해 만듭니다. `config/config.yaml`과 `config/models.yaml`은 git에 추적되지 않는 사용자별 파일이고, `frameworks.yaml`은 추적되는 CDN 목록입니다.

```bash
cp config/config.yaml.sample config/config.yaml
cp config/models.yaml.sample config/models.yaml
```

두 파일이 없으면 `Config file not found ... Copy ... .sample ... first.` 오류로 중단합니다.

## 빠른 시작

```bash
# 1. 재디자인할 HTML을 input/ 에 둔다 (예: input/index.html)
# 2. 저장소 루트에서 실행한다 (config/, prompts/, input/, output/ 경로는 현재 디렉터리 기준)
redesign
# 3. 결과를 output/run_YYYYMMDD_HHMMSS/ 에서 확인하거나 뷰어로 연다
show-pages        # http://localhost:<viewer.port> 로 접속
```

## CLI

| 명령 | 엔트리포인트 | 설명 |
|---|---|---|
| `redesign` | `wra.cli:main` | `input/`을 처리하는 전체 파이프라인 실행 |
| `show-pages` | `wra.viewer.server:main` | 결과 뷰어와 어드민 콘솔(`/admin`) 실행 |
| `admin-console` | `wra.viewer.server:main` | `show-pages`와 같은 진입점의 별칭 |

`redesign`과 `show-pages`는 명령줄 옵션을 받지 않습니다. 인자를 붙이면 무시되고 곧바로 실행됩니다(예: `redesign --help`는 도움말이 아니라 파이프라인 실행입니다). 실행 동작은 아래 설정 파일로 바꿉니다.

| 바꾸고 싶은 동작 | 설정 키 | 기본값 (config.yaml.sample / models.yaml.sample 기준 설명) |
|---|---|---|
| 입력 폴더 | `input.directory` | `input` |
| 처리 범위 | `input.mode` | `entry` (`entry` / `pages` / `site`) |
| 진입 페이지 지정 | `input.entry` | `null` (자동 선택) |
| 콘텐츠 자유도 | `content.freedom` | `low` 등 (아래 표 참고) |
| 최대 회차 | `pipeline.max_iterations` | `30` |
| 브라우저 평가 | `browser.enabled` | `true` |
| 미디어 비전 | `input.vision.enabled` | `true` |
| 샘플링 시드 | `ollama.seed` | `"random"` (정수, `"random"`, `null` 중 선택) |

## 설정

설정은 세 파일에 나뉘어 있고, 최상위 키마다 한 파일에만 있어야 합니다. 로더는 `config/config.yaml`, `config/models.yaml`, `config/frameworks.yaml` 순서로 병합합니다.

| 파일 | 추적 여부 | 담긴 키 |
|---|---|---|
| `config/config.yaml` | 사용자별 (`.sample` 복사) | `input`, `creator`, `design`, `content`, `browser`, `pipeline`, `recovery`, `logging`, `viewer` |
| `config/models.yaml` | 사용자별 (`.sample` 복사) | `ollama`, `models` |
| `config/frameworks.yaml` | git 추적 | `frameworks` (CSS/JS 프레임워크 CDN 목록과 SHA-256) |

### 콘텐츠 자유도 (`content.freedom`)

원본 콘텐츠를 얼마나 벗어날 수 있는지 정합니다. 값은 `low`, `medium`, `high`, `ultra`, `madmax` 중 하나입니다.

| 값 | 의미 |
|---|---|
| `low` | 원본 콘텐츠를 그대로 유지 |
| `medium` | 사소한 추가·삭제·문구 변경만 허용, 의미는 보존 |
| `high` | 원본 기준으로 다시 쓰기·삭제·추가 허용 |
| `ultra` | 자유 작성. 원본 콘텐츠는 참고 자료 |
| `madmax` | 주제에 맞게 처음부터 작성. 정체성과 사실 기록만 고정 |

`low`와 `medium`은 채워진 콘텐츠 묶음을 모두 배치해야 합니다. 날짜·숫자·이름과 그 짝은 모든 단계에서 정확해야 합니다. 브리프 모드에서는 `madmax`로 강제되며, 여러 페이지 사이트 재구성(SitePlanner)은 `madmax`이면서 `input.mode`가 `entry`가 아닐 때만 실행됩니다.

### 모델 설정 (`models.yaml`)

`ollama` 블록:

| 키 | 설명 |
|---|---|
| `base_url` | LLM 서버 주소 |
| `keep_alive` | 모델을 메모리에 유지할 시간 (예: `"30m"`) |
| `temperature` | 샘플링 온도 (`0.7`) |
| `seed` | 정수, `"random"`, `null` 중 하나 |
| `num_predict` | 요청당 최대 생성 토큰 수. `null`이면 서버 기본값, `-1` 무제한, `-2` 컨텍스트 끝까지. 너무 작으면 Generator HTML이 잘리고 재시도도 같은 상한에 걸린다 (`null`) |
| `top_p` | 누적 확률 컷오프, 0~1 (`null`) |
| `top_k` | 가능성 높은 상위 k개 토큰에서만 샘플링, 1 이상 (`null`) |
| `min_p` | 최상위 토큰 확률 대비 이 비율 미만의 토큰 제외, 0~1 (`null`) |
| `repeat_penalty` | 반복 억제, 0 이상이며 1보다 크면 반복을 억제 (`null`) |
| `repeat_last_n` | 반복 억제가 되돌아보는 범위. `-1`은 `num_ctx`, `0`은 끔 (`null`) |
| `presence_penalty` | 이미 등장한 토큰에 대한 페널티 (`null`) |
| `frequency_penalty` | 등장 횟수에 비례한 페널티 (`null`) |
| `stop` | 생성을 끝내는 문자열 목록 (`null`) |
| `num_gpu` | GPU로 오프로드할 레이어 수, 0 이상 (`null`) |
| `num_thread` | CPU 스레드 수, 1 이상 (`null`) |
| `num_batch` | 프롬프트 배치 크기, 1 이상 (`null`) |

위 샘플링 옵션(`temperature` 포함)은 모두 `null`이면 서버 기본값이 적용되며, 일부 서버(exo 등)는 일부 옵션을 조용히 무시할 수 있습니다. 같은 키를 모델 항목(`{name, think, timeout, temperature, ...}`)과 `models.single`에도 쓸 수 있고, `models.single.role_options.<역할>`로 단일 모델 모드에서 역할별로 덮어쓸 수도 있습니다. 우선순위는 `ollama` < 모델 항목 < `models.single.role_options` < 각 단계가 요청마다 지정하는 값이며, 같은 역할 풀에 같은 모델 이름을 서로 다른 옵션으로 두 번 넣으면 시작 시 거부됩니다. 단일 모델 모드의 `exclude_roles` 역할은 자기 풀 항목을 그대로 쓰므로 `models.single`의 옵션과 `role_options`가 적용되지 않습니다.

`models` 블록은 역할(role)별 모델 풀입니다. 각 항목은 모델 이름 문자열 또는 `{name, think, timeout}` 객체이며, `timeout`을 생략하면 900초입니다.

| 역할 키 | 용도 | 비어 있을 때 |
|---|---|---|
| `analyzer` | HTML → FeatureModel | — |
| `designer` | FeatureModel → DesignSpec | — |
| `generator` | DesignSpec → HTML | — |
| `refiner` | 최고 결과의 국소 수정 | `generator` 풀 사용 |
| `evaluator` | 페이지 점수 평가 | — |
| `vision` | 원본 이미지와 스크린샷 판독 | 미디어 비전 생략 |
| `creator` | 브리프로 사이트 작성 | `designer` 풀 사용 |

단일 모델 모드 (`models.single`): `enabled: true`이면 모든 역할이 `single.name` 모델 하나를 사용하고, 역할별 풀은 무시됩니다. `num_ctx`를 지정하면 모든 요청의 컨텍스트 창이 그 값으로 고정됩니다. 이 모드에서는 그 모델이 비전 모델을 겸하므로 멀티모달이어야 합니다.

### 주요 설정 (`config.yaml`)

| 블록 | 키 | 설명 |
|---|---|---|
| `input` | `directory`, `mode`, `entry`, `asset_directory` | 입력 위치, 처리 범위, 진입 페이지, 에셋 폴더(`assets`) |
| `input` | `max_css_bytes`, `max_js_bytes` | 스타일·스크립트 요약을 위해 읽을 원본 CSS/JS 상한 (원문은 모델에 보내지 않음) |
| `input.vision` | `enabled`, `min_bytes`, `min_dimension`, `max_images`, `screenshot`, `reveal_animations`, `concurrency`, `cache_directory` | 이미지 판독과 원본 스크린샷. 캐시는 파일 내용 기준 (`.cache/vision`) |
| `creator` | `max_pages` | 브리프 모드에서 만들 최대 페이지 수 (`12`) |
| `browser` | `enabled`, `timeout_ms`, `screenshot`, `evaluation_max_pixels`, `viewports` | Playwright 평가. 뷰포트는 기본 desktop 1440×900, tablet 768×1024, mobile 390×844 |
| `pipeline` | `max_iterations`, `evaluation_threshold`, `termination.enabled`, `termination.patience` | 회차 상한, 목표 점수, 최고점이 `patience`회 갱신되지 않으면 종료 |
| `pipeline.refine` | `enabled`, `redesign_after_stalls`, `weakest_dimensions` | 2회차부터 최고 결과를 국소 수정. 연속 실패 시 전체 재설계로 복귀. 한 번에 고칠 최저점 항목 수 |
| `pipeline.output` | `save_mode` | 저장 범위 (`all` 또는 `best`) |
| `recovery` | `max_retries`, `initial_num_ctx`, `initial_ceiling_num_ctx`, `max_num_ctx`, `growth_power`, `*_output_headroom_tokens` | 응답이 잘리거나 형식이 틀릴 때의 재시도와 컨텍스트 창 확장 정책 |
| `logging` | `level`, `console_level`, `directory` | 로그 수준과 저장 폴더 (`log`) |
| `viewer` | `host`, `port`, `debug`, `output_root`, `score_*_threshold`, `admin.*` | 뷰어와 어드민 설정 (아래 참고) |

`browser.evaluation_max_pixels`는 평가 스크린샷의 최대 픽셀 수입니다. `null`이면 제한하지 않습니다.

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
- 입력 폴더 밖을 가리키는 링크나 심볼릭 링크는 건너뜁니다.

| `input.mode` | 동작 |
|---|---|
| `entry` | 진입 페이지 한 장만 재디자인 |
| `pages` | HTML 파일을 각각 독립적으로 재디자인 |
| `site` | HTML 파일 전부를 재디자인하고 사이트 컨텍스트를 공유 |

HTML이 없고 `.md`, `.txt`, `.yaml`, `.yml` 브리프만 있으면 작성기(creator) 모드로 동작해 `creator.max_pages`까지 페이지를 새로 만듭니다.

## 출력 레이아웃

실행마다 `output/run_YYYYMMDD_HHMMSS/` 폴더가 생깁니다. 같은 초에 두 번 실행하면 폴더 생성에서 실패합니다.

```
output/run_YYYYMMDD_HHMMSS/
├── config.json              # 실행 시점 설정 스냅샷 (비밀번호 제외) + resolved_seed
├── result.json              # 실행 결과 기록
├── <slug>.html              # 페이지별 최종 HTML
├── data/
│   ├── brief.json           # 브리프 모드: 작성 계획
│   └── <slug>/              # 페이지별 입력 산출물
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
            ├── browser/         # 뷰포트별 스크린샷
            ├── route.json       # 회차 경로와 refine 실패 여부
            └── floor.json       # 입력 품질 하한 판정
```

이 밖에 다음 위치를 씁니다. 모두 현재 디렉터리 기준 상대 경로입니다.

| 경로 | 내용 |
|---|---|
| `log/` | 로그 파일 (`logging.directory`) |
| `.cache/vision` | 이미지 판독 캐시 (같은 입력이면 비전 호출 생략) |
| `.cache/frameworks` | 프레임워크 CDN 캐시 (`scripts/prefetch_frameworks.py`로 미리 받기 가능) |
| `.cache/http` | HTTP 캐시 |

## 뷰어와 어드민 콘솔

```bash
show-pages        # 또는 admin-console
```

시작 시 `http://localhost:<viewer.port>`와 `http://localhost:<viewer.port>/admin`을 출력합니다.

결과 뷰어 (`/`):

| 경로 | 내용 |
|---|---|
| `/` | `viewer.output_root`(기본 `output`)의 실행 목록과 점수 배지 |
| `/run/<run_id>` | 실행 상세 (페이지별 최종 결과) |
| `/run/<run_id>/iteration/<n>` | 회차별 HTML과 평가 |
| `/run/<run_id>/features` | FeatureModel |
| `/raw/...`, `/json/...` | 원본·최종·회차 HTML과 JSON 산출물 |

어드민 콘솔 (`/admin`):

| 경로 | 기능 |
|---|---|
| `/admin/login`, `/admin/logout` | 로그인 (비밀번호가 설정된 경우) |
| `/admin/process`, `/admin/process/start`, `/admin/process/stop` | 파이프라인 실행과 중지 (`admin.allow_run`) |
| `/admin/logs` | 로그 열람과 내려받기 |
| `/admin/input` | 입력 폴더 보기, 편집, 업로드, 삭제 (`admin.allow_input_edit`) |
| `/admin/config` | `config/*.yaml` 편집 (`admin.allow_config_edit`) |
| `/admin/security` | 보안 상태 |

`viewer.admin` 설정:

| 키 | 설명 |
|---|---|
| `enabled` | 어드민 콘솔 사용 여부 |
| `password` | 비밀번호. 비우면 로그인 없이 루프백(127.0.0.1)에서만 열린다 |
| `session_hours` | 로그인 세션 유지 시간 |
| `allow_config_edit` / `allow_run` / `allow_input_edit` | 설정 편집, 실행, 입력 편집 허용 여부 |
| `log_tail_lines` | 로그·실행 출력 화면에 보여 줄 마지막 줄 수 |
| `run_command` | 실행 버튼이 띄울 명령. 비우면 현재 파이썬으로 `-m wra.cli` 실행 |

비밀번호는 환경 변수 `WRA_ADMIN_PASSWORD`가 설정 파일 값보다 우선합니다. 설정 파일에 비밀번호를 두지 말고 환경 변수를 쓰기를 권장합니다.

```bash
WRA_ADMIN_PASSWORD='<비밀번호>' show-pages      # POSIX 셸
```

`viewer.host`를 `0.0.0.0`처럼 외부 인터페이스로 열면 같은 네트워크의 다른 기기에서 접근할 수 있습니다. 이때는 어드민 비밀번호를 반드시 설정합니다. 서버는 Host 헤더를 검사해 DNS 리바인딩 공격을 막으며, 허용되는 호스트 이름은 루프백, IP 주소 리터럴, 그리고 바인드 주소와 같은 이름입니다. `viewer.debug`는 `false`로 둡니다. 디버그 모드는 예외 발생 시 대화형 파이썬 콘솔을 노출합니다.

## 테스트

테스트 의존성은 `.[test]` extra로 설치합니다. 저장소 루트에서 실행합니다.

```bash
pytest                          # 전체
pytest tests/test_adherence.py  # 파일 단위
```

`tests/`에는 `test_*.py` 파일이 87개 있습니다.

## 저장소 구조

| 경로 | 내용 |
|---|---|
| `src/wra/` | 패키지 본체 (아래 표) |
| `config/` | 설정 파일 (`*.sample` 원본 포함) |
| `prompts/` | 역할별 프롬프트 (`analyzer`, `creator`, `designer`, `evaluator`, `generator`, `refiner`) 15개 |
| `scripts/` | 벤치마크와 유틸리티 스크립트 (아래 표) |
| `benchmarks/` | 벤치마크 샘플과 실험 기록 (`benchmarks/README.md` 참고) |
| `tests/` | 테스트 |
| `input/`, `output/`, `log/` | 실행 입력과 결과, 로그 (실행 시 사용) |

`src/wra/` 하위 패키지:

| 패키지 | 역할 |
|---|---|
| `core/` | 설정 모델, 입력 탐색, 준비 단계, 회차 엔진, 결과 저장 |
| `analyzer/` | HTML 분석, 에셋 추출, 비전 판독 |
| `designer/` | 디자인 계획, DesignSpec 스키마, 사이트 계획 |
| `generator/` | HTML 생성과 자동 보정(repair) 모듈 |
| `validator/` | HTML 구조·사실·언어·디자인 검증 |
| `browser/` | Playwright 렌더링과 브라우저 평가 |
| `evaluator/` | LLM 평가와 스크린샷 준비 |
| `creator/`, `refiner/` | 브리프로 사이트 작성, 최고 결과의 국소 수정 |
| `llm/` | Ollama 클라이언트, 모델 선택, 사전 점검, 응답 복구 |
| `viewer/` | 결과 뷰어, 어드민 콘솔, 설정 편집 |

`scripts/`:

| 스크립트 | 용도 |
|---|---|
| `run_bench.py` | 벤치마크 샘플을 `redesign`으로 차례로 실행. 샘플마다 `config/config.yaml`을 바꾸고 원래 파일을 복원 |
| `aggregate_quality_bench.py` | 저장된 품질 벤치마크 결과 집계 (모델·브라우저 호출 없음) |
| `reevaluate_bench.py` | 저장된 회차를 현재 평가기로 다시 채점 |
| `replay_eval_experiment.py` | 저장된 회차를 컨텍스트 크기·스크린샷 크기 조건별로 재평가 |
| `discrimination.py` | 원본과 망가뜨린 변형을 채점해 평가기의 변별력 확인 |
| `prefetch_frameworks.py` | CDN 프레임워크 목록을 캐시로 미리 내려받기 (오프라인 브라우저 평가용) |
| `design_prompt_bench.py` | 디자인 프롬프트 벤치마크 (인자는 `argparse`로 받음) |
| `measure_browser_craft.py` | 브라우저 제작 품질 측정 (인자는 `argparse`로 받음) |

## 참고 및 제약

- 실행 위치: `config/`, `prompts/`, `input/`, `output/` 경로가 모두 현재 디렉터리 기준이므로 저장소 루트에서 실행합니다.
- 모델 점검: 시작할 때 설정한 모델이 서버에 있는지 확인하고, 없으면 `Model(s) not found on ...` 오류로 중단합니다. 비전 모델과 평가 모델은 경고만 남깁니다.
- 점수 척도: 평가 점수는 10점 만점입니다. `pipeline.evaluation_threshold`의 기본값 `10.1`은 만점보다 높아서, 목표 점수로는 도달하지 않습니다. 실제 종료는 `termination`(patience)이나 `max_iterations`로 결정됩니다.
- 로그 위치: 로그는 `logging.directory`(기본 `log`)에 쌓입니다. 긴 실행은 로그 파일을 함께 확인합니다.
- 생성 결과는 모델과 샘플링 설정에 따라 달라집니다. 재현이 필요하면 `ollama.seed`에 정수를 지정합니다.
- 설정 값은 `config/*.yaml`을 직접 고치거나 어드민 콘솔(`/admin/config`)에서 고칠 수 있습니다. 어드민에서 저장하면 파일이 바로 바뀝니다.
