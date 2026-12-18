# DFAM Log Plotter 구조

Windows 단일 프로세스에서 PySide6와 QFluentWidgets로 화면을 구성한다. 실행은 `python main.py`다. 진입점은 실행과 기존 Python 가져오기 경로를 유지한다. 내부 구현은 실제 소유 모듈에서 가져온다. 가령 `from main import CsvPlotPanel`은 계속 가능하며, 신규 화면은 `app.plot_panel`에서 가져온다.

## 주요 연결

화살표는 호출 또는 데이터 요청 방향이다. 신호로 돌아오는 결과와 호환용 재노출은 생략했다.

```mermaid
flowchart TD
    Entry[main.py] --> Boot[app.bootstrap]
    Boot --> Window[app.main_window.MainWindow]
    Window --> Paths[app.paths / QSettings]
    Window --> Panel[app.plot_panel.CsvPlotPanel]
    Window --> Latest[latest_tube_logs]
    Latest --> Discovery[process_logs.discovery]
    Panel --> Controls[plot_controls / plot_dialogs]
    Panel --> Chart[rendering / PlotArea / PowerChartView]
    Panel --> CSV[process_logs.csv_data]
    Chart --> Samples[process_logs.plot_data / comparison]
    Samples --> CSV
    Panel --> Stats[Step Statistics / Reference Comparison]
    Stats --> Calc[process_logs.statistics]
    Calc --> CSV
    Panel --> Run[app.history_dialog]
    Run --> History[process_logs.history]
    History --> CSV
    History --> Boat[boat_history]
    Window --> Timeline[boat_timeline]
    Timeline --> Boat
    Window --> Gas[gas_usage_dialog]
    Gas --> Flow[gas_usage]
    Flow --> Sources[gas_usage_sources]
    Flow --> Report[gas_usage_report]
    Flow --> Store[gas_usage_storage / gas_usage_cache]
    Window --> Heat[heater_life_dialog / heater_monitor]
    Heat --> Life[heater_life / heater_spike]
    Heat --> Baseline[heater_baseline / heater_selection]
    Life --> Measurements[heater_trace / heater_measurements]
    Heat --> Performance[heater_performance / SQLite]
    Performance --> Matrix[heater_matrix]
    Performance --> Forecast[heater_forecast]
    Heat --> Views[heater_performance_view / heater_matrix_view / heater_performance_charts]
    Views --> Map[heater_health_map]
    Map --> Forecast
    Life --> Discovery
    Life --> Stamp[utils.source_metadata]
    Store --> Stamp
```

## 어디를 수정할까

| 요청 | 구현 위치와 검토할 경계 |
|---|---|
| 시작·아이콘·로그 | `app/bootstrap.py`가 Windows 앱 ID, 아이콘, 스타일, 이벤트 루프를 설정한다. 개발 시 루트, one-file 실행 시 `sys._MEIPASS`에서 아이콘을 찾는다. `app/logging_setup.py`가 `utils/logger.py`와 기존 대체 로거를 연결한다. |
| 메뉴·파일 트리·경로 | `app/main_window.py`의 MainWindow, TreeFilterProxyModel이 화면 연결, 정렬·검색, 종료를 담당한다. `app/paths.py`에 폴더 검증과 QSettings 매핑을 둔다. `fluent_ui.py`와 `ui_theme.py`는 공통 스타일이다. |
| 그래프와 입력 | `app/plot_panel.py`가 열린 파일, 선택 상태, 여러 PlotArea와 화면 명령을 조정한다. `plot_controls.py`는 도구 모음과 그리드, `plot_dialogs.py`는 선택·범위·기준선 입력, `chart_widgets.py`는 툴팁과 색상 순서를 담당한다. |
| 축·선·마우스 | `app/rendering.py`가 축·시리즈·마커를 만든다. `plot_area.py`의 PlotArea가 그래프별 축, 시리즈, 기준선, 비교 범위를 보유한다. `chart_view.py`의 PowerChartView가 히트 테스트, 드래그, 더블클릭과 Crosshair를 처리한다. |
| 공정 CSV·Step·Alarm | `process_logs/csv_data.py`에 읽기·열 인식·시간축, `plot_data.py`에 표시 구간·센서 마스크·알람 조건을 둔다. Qt를 가져오지 않는다. |
| 파일 비교·최신 Tube | `latest_tube_logs.py`가 `process_logs/discovery.py`의 파일명 검색 결과를 보여 준다. `comparison.py`가 공통 센서와 좌표를 산출하고 `render_comparison`이 그린다. |
| 통계·Reference | `step_statistics.py`, `reference_comparison.py`는 대화상자와 기존 API다. 분석과 통계 Excel 형식은 `process_logs/statistics.py`에서 관리한다. Reference 창에는 기준 로그를 읽는 함수를 전달한다. |
| Run History | `app/history_dialog.py`는 기간, 표 모델, 막대·원 차트와 작업 수명을 관리한다. 스캔, 첫 행의 동적 열, 집계, 전체 조회 캐시와 Excel은 `process_logs/history.py`가 담당한다. |
| Gas Usage | `gas_usage_dialog.py`, `gas_usage_cards.py`가 설정과 화면을 담당한다. `gas_usage_sources.py`가 기간·후보·중첩 그룹, `gas_usage.py`가 청크 읽기와 적분, `gas_usage_storage.py`가 디스크 정렬, `gas_usage_cache.py`가 재사용 판단, `gas_usage_report.py`가 결과표·Excel을 맡는다. |
| Heater | `heater_life.py`의 scan과 `heater_spike.py`의 회귀 계산은 Step 진단과 전체 Step 성능 진단이 공유한다. 기존 자동 기준·승인·판정은 `heater_selection.py`와 `heater_baseline.py`에서 관리한다. 설정·수정은 `heater_settings.py`, `heater_reference_dialog.py`, 표시는 `heater_life_dialog.py`, `heater_widgets.py`, `heater_charts.py`, `heater_log_review.py`에서 찾는다. [판정 기준](../HEATER_DIAGNOSTICS.md)을 먼저 확인한다. |
| Heater 성능·예측 | HeaterScan 작업자가 `heater_measurements.py`에 파싱한 열을 전달한다. `heater_performance.py`에서 SQLite 캐시, 기준표 버전, 최초 판정 보존을 처리한다. Tube 1 선정은 `heater_matrix.py`, 관측시간·HPI·HHI·DR·RUL은 `heater_forecast.py`를 수정한다. Qt 화면과 분석창 확인은 `heater_performance_view.py`, `heater_matrix_view.py`, `heater_performance_charts.py`에서 담당한다. |
| Boat·Tube | `boat_history.py`가 두 이력 형식을 읽고 RunIndex, 대기 구간, Abort를 계산한다. `boat_timeline.py`가 기간 선택·필터·조회·표시를 담당한다. |

루트의 기존 독립 기능 모듈은 호출 경로를 유지한다. `tests/`에는 합성 회귀 테스트, `benchmarks/`에는 측정 프로그램, `scripts/`에는 Windows 검사 도구가 있다. `icons/`, `third_party/`는 배포 리소스와 라이선스다. 로컬 로그·설비 데이터 폴더와 `build/`, `dist/`는 소스에 포함하지 않는다.

## 데이터 계약과 수명

1. 파일 더블클릭으로 원본 인덱스를 복원한 뒤 `load_csv`가 읽기와 정규화 검사를 마치면 열린 파일을 교체한다. 읽기에 실패하면 이전 그래프를 유지한다. 인코딩 순서는 UTF-8, UTF-8-SIG, CP949, EUC-KR이다.
2. 첫 열의 날짜 변환 성공 수가 양수이고 행 수의 80%를 내림한 값 이상이면 날짜축이다. 그 밖에는 숫자축이나 행 번호를 쓴다. 원본 순서를 유지하고 Step 검색용 인덱스만 안정 정렬한다. 같은 시각이면 마지막 샘플을 찾는다.
3. 표시 구간은 양 끝을 포함한다. 선택한 열과 행을 한 번 준비하고 각 센서에서 독립적으로 유한한 값만 그린다. 날짜 좌표는 로컬 시각 기준 밀리초다. 최초 유효 날짜의 Alarm 파일에서 Main 및 대상 Tube의 Set 이벤트를 시각별로 묶는다.
4. 파일 비교는 파일별 첫 200행으로 공통 수치 열을 찾고 사용자 선택 뒤 전체 파일을 읽는다. 경과 시간 비교와 행 번호 비교는 별도 정렬 규칙을 따른다. 통계는 파일 순서의 연속 Step 구간과 발생 순번을 사용한다. 이 규칙을 서로 대체하지 않는다.
5. `DFAM/LogPlotter`의 `paths/*` 키를 유지한다. 폴더 변경 시 패널의 History 스냅샷을 폐기하고 Heater 원본을 갱신한다. Gas용 ProcLog는 일시적으로 접근할 수 없어도 지정 경로를 유지한다.

## 작업자와 GUI 스레드

| 화면 | 요청과 완료 처리 |
|---|---|
| History·최신 Tube·Timeline | QObject 신호와 스레드 풀로 검색한다. 취소 이벤트, 현재 요청 여부를 확인하고 창에서 결과를 적용한다. Timeline은 일별 이력이 없으면 운전별 이력으로 조회한다. |
| Heater Monitor | 타이머와 최대 스레드 수 1인 풀을 사용한다. 설정·경로·기준선이 바뀐 작업은 재요청하고 종료 시 중단 후 기다린다. 창과 모니터가 진단 결과를 공유한다. |
| Gas Usage | QThread의 중단 요청과 진행·결과 신호를 사용한다. 계산 중 경로 변경을 막고 종료 시 취소 후 창 닫기를 다시 시도한다. `background_work.py`는 해당 작업 스레드의 Windows 자원 우선순위를 복구한다. |
| CSV·차트·통계·내보내기 | 현재 동기 호출이다. 큰 입력의 GUI 점유는 [성능 문서](PERFORMANCE.md)에서 추적한다. 새 작업은 계산 결과와 Qt 객체 생성을 구분하고 취소·재진입·종료를 먼저 검증한다. |

기능 확장 시 [개발 지침](DEVELOPMENT_GUIDELINES.md)과 [기능별 검사표](TESTING.md)를 따른다. 기존 분석의 독립성이 필요한 경우 `tests/test_process_data.py`의 별도 프로세스 import 검사에 추가한다.
