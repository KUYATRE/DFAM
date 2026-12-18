# 회귀 검증

## 실행

Windows에서 Python 3.14 가상환경을 준비한 뒤 프로젝트 루트에서 실행한다.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_plot_characterization.py" -v
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm CsvPlotApp.spec
```

첫 명령은 전체 검사이며 두 번째 명령으로 그래프와 History 변경을 빠르게 재검증할 수 있다.
대부분의 UI 테스트는 Qt offscreen에서 실행한다. Windows 최소화 알림 테스트는
별도 프로세스에서 `windows` 플랫폼을 사용하므로 대화형 세션에서 실행한다.
해당 테스트는 알림 API 호출을 확인한다. 실제 작업 표시줄 표시는 별도로 확인한다.
성능 측정 방법과 합성 데이터 규모는 [성능 문서](PERFORMANCE.md), 버전별 결과는
[리팩토링 보고서](REFACTORING_REPORT.md)를 참고한다.

## Windows 자동 검사

런타임은 `requirements.txt`로 설치한다. 검사 환경에는 추가로 다음 명령을 사용한다.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\scripts\run_tests.cmd
.\scripts\check_quality.cmd
Copy-Item metrics.json "$env:TEMP\dfam-prior.json"
# 다음 변경을 적용한 뒤
.\scripts\check_quality.cmd --compare "$env:TEMP\dfam-prior.json"
.\scripts\run_benchmarks.cmd --repeat 3 --output "$env:TEMP\dfam-perf.json"
```

- 스크립트는 루트의 `.venv`가 있으면 우선 사용한다. 검사 스크립트 자체가 전체 테스트를 실행하므로 일반 테스트만 필요할 때는 `run_tests.cmd`로 충분하다.
- Ruff는 E9와 F 규칙을 검사한다. Radon과 Python AST는 프로그램 함수 복잡도, 파일·클래스·함수 규모와 내부 import 관계를 `metrics.json`에 기록한다. 순환 참조가 발견되면 실패하고 규모 초과는 검토 목록으로 표시한다. 새 최상위 패키지를 만들면 `scripts/metrics.py`의 inventory에 포함한다.
- Coverage.py는 프로그램 문장 커버리지를 콘솔과 `coverage.json`에 기록한다. 테스트, 벤치마크, 빌드, 도구와 Qt 가상 모듈은 제외한다. Windows 알림 하위 프로세스와 별도 실행 파일은 부모 커버리지에 합치지 않는다. 커버리지 하락과 새 복잡도 초과는 변경 이유와 테스트 공백을 함께 검토한다.
- UI 테스트는 위젯 생성 전에 Fluent 테마를 초기화한다. 테스트 모의 객체는 실제 사용 모듈에서 교체한다. 예를 들어 설정은 `app.main_window.QSettings`, 이력 조회는 `process_logs.history.scan_history_logs`를 사용한다.

## 기능별 자동 검사

표의 파일명은 `tests/test_<이름>.py` 기준이다. 수치는 각 테스트의 합성 입력에 대한
기준값이다. 공정 설정이나 판정 임계값으로 사용하지 않는다.

| 기능 | 테스트 | 유지할 동작과 기준값 |
|---|---|---|
| 분석 모듈 독립성 | process_data | Qt 없이 가져오기, Step 열 우선순위, 원본 보존, 역순 시각에서 통계와 비교의 서로 다른 처리, History 스냅샷 갱신·정렬 |
| CSV와 시간축 | process_plots, plot_characterization | CP949 한글, BOM·공백 정규화 후 중복 열 거부, 읽기 실패 시 이전 제목·데이터 유지, 밀리초 경계, 잘못된 시각, 숫자·행 번호 대체 |
| 센서와 좌우 축 | process_plots, plot_characterization | 다른 센서가 결측이어도 피크 99 보존, 중복 시각 모두 표시, 무한대 제외, 수동 범위 역전 보정, 첫 두 선 색과 두께, 축별 초기화 |
| 그래프 조작 | plot_characterization, process_plots | 추가·삭제·마지막 그래프 보호, 역방향 범위, 2초 미만 확대 거부, 마우스 드래그·전체 범위 복원·더블클릭 기준선, Crosshair 근접값·동률·양 끝·Step 표시 |
| Alarm | plot_characterization | Tube ID 12에서 TUBE02와 Main의 Set만 표시, 같은 시각 2건을 빨간 점 하나와 Step·설명 두 줄로 묶음, 열 누락 파일 재조회 시 이전 마커 제거 |
| 파일 비교·최신 Tube | plot_characterization, latest_tube_logs | 공통 수치 열, Step 필터, 경과 초·Index 정렬, 비교 축 복원, 장비별 동일 Tube명 구별, 레시피별 최신 5건 선택·취소 및 대상 그래프 유지 |
| Step 검출·통계 | step_statistics, process_plots | 중복 시각 마지막 Step, 반복 Step 1·2·1을 별도 구간으로 계산, 지속시간 5·4·3초, 첫 온도 평균 12, 결측·자정·역순, 센서 검색과 Excel 값·자료형 |
| Reference Comparison | reference_comparison | 발생 순번별 연결, 시간 차이 2·0·1초, 첫 평균 차이 25%, 분모 0과 음수, 비교 불가·부분 구간, CSV 교체와 Excel |
| History | run_history, plot_characterization | 기간 밖 파일 읽기 제외, 폴더명과 Abort 필터, 조회 취소와 이전 결과 무시, Excel 6개 시트 순서·동적 열·날짜별 2건 중 중단 1건·Tube별 및 레시피별 집계 |
| Gas Usage | gas_usage | 1분간 N₂·O₂ 각 1 ft³, 불규칙 간격 0.875 ft³, 월 경계 0.25·0.75 ft³, 중복·역순·잘못된 행, HMI 시각 편차, 청크 경계, 겹침, 기간·월별 화면과 Excel |
| Gas 캐시와 작업 | gas_usage, analysis_contracts | 날짜·설정·추가·수정·삭제·읽는 중 변경, 디스크 실패와 인코딩 재시도, SQLite 키와 페이로드, 재조회 시 CSV 미개방, 취소 후 완료분 재사용, 종료 시 작업 정리 |
| Heater Life·Spike | heater_life | 불규칙 표본 회귀, MV·Boat·Step 경계, Abort, 원본 재검토, 18·2·13의 Run 중앙값 13, EWMA, 연속 판정, 캐시와 설정 이관, 카드와 상세 화면 |
| Heater Baseline·Reference·Monitor | heater_reference, heater_life | 안정 구간 자동 선택·고정, 조건별 등록과 교체, 수정·복원·재계산과 과거 시점 재현, 실패 시 이전 기준 유지, 경로 변경과 중복 알림 억제 |
| Heater 성능·예측 | heater_performance | 3×3 기준·출처, 시간순 보충, 손상·Abort, Revision, 독립 설비와 교체, 실제 Timestamp·품질, 관측 구간 합집합, HPI·HHI·DR·RUL, 회귀 보류, 당시 기준과 현재 기준, 선택 무효화, 설정·차트 전환 |
| Heater Health Map | heater_performance.DashboardTests | 증감 부호·반올림·결측, 설비 분리, Zone 정렬, 교체 대기, Recipe 필터, 지도·결과표·과거 Run 선택 동기화. Windows에서 [합성 화면](HEATER_HEALTH_MAP.md)과 범례·선택 테두리·상세 연결을 대조한다. |
| Boat History·Boat/Tube Timeline | boat_timeline | 두 형식 전환, 기간 밖 파일 미개방, 변경분 갱신, 동일 Boat 연속 Abort 1·2·0·1, 횟수 초기화, 겹침·자정·대기시간, 필터·막대 선택·툴팁·스크롤 |
| 탐색·설정·시작 | fluent_navigation, proc_log_settings, tree_sorting | 버전 표시와 spec·릴리스 일치, 경로 저장·취소·재시작, ProcLog 구분, 자연 정렬·날짜·검색·원본 인덱스, 페이지 전환 시 상태 유지, 계산 중 경로 변경과 종료 |

## 수동 확인 항목

실행 환경, 버전, 데이터 조건과 관찰 결과를 남긴다. 아래는 점검 절차이며 실제 수행 결과는 보고서에서 구분한다.

1. 별도 Windows 테스트 계정에서 `python main.py`와 `dist/LogPlotter_v<버전>.exe`를 각각 실행한다. 창 제목·아이콘·기본 페이지·메뉴·버튼 위치, 최소화·복원과 정상 종료를 확인한다.
2. 같은 합성 로그로 직전 버전과 나란히 비교한다. 화면 배율·테마·창 폭을 바꾸고 그래프 배치, 색상, 범례, 양쪽 축, 단축키와 마우스 동작을 확인한다.
3. 1초 간격 11점(0~10)에서 차트 폭 15%부터 85%까지 드래그해 2~8만 보이는지 확인한다. 축 클릭으로 범위를 넓히고 Reset Zoom으로 11점을 복원한다. 더블클릭으로 X·Y 기준선을 설정하고 Crosshair 및 Alarm 툴팁 전환을 확인한다.
4. 대용량 파일 열기와 비교·재표시 중 응답성을 관찰한다. History·Gas·Heater·Timeline에서 연속 요청, 취소, 창 닫기, 재진입을 시험한다. 이전 작업의 결과가 새 선택을 덮지 않는지 확인한다.
5. 직전 버전에서 생성한 테스트용 설정과 캐시 복사본을 열어 경로와 조회값을 대조한다. History·Step·Reference·Gas 출력은 Excel에서 시트 순서, 헤더, 단위와 표시 형식을 확인한다.
6. 승인된 현장 검증 환경에서 외부 HMI 연동, 실제 파일 갱신 중 조회, 권한 오류, Windows 작업 표시줄 알림을 별도 확인한다. Heater 판정 현장 검증 범위는 [진단 문서](../HEATER_DIAGNOSTICS.md)를 따른다.

## 테스트 작성과 데이터 관리

- 변경 전 통과했던 검사를 유지한다. 의심 동작은 재현 조건과 기존 결과를 [기술 부채](TECHNICAL_DEBT.md)에 기록하고 별도 수정에서 기대값을 결정한다.
- 계산은 UI 없이 입력과 출력을 검증한다. 서로 다른 기능의 중복 시각·누락·정렬 정책을 하나로 가정하지 않는다. 출력 검사는 Excel을 다시 읽어 셀 값과 열 순서를 대조한다.
- UI 검사는 실제 위젯·시그널을 사용하고 파일 선택 등 외부 입력만 대체한다. 비동기 검사는 제한 시간과 종료 정리를 두고 취소 직후와 늦게 도착한 결과를 포함한다.
- `TemporaryDirectory`에 합성 CSV, 테스트용 INI, SQLite와 Excel을 만들고 핸들을 닫은 뒤 정리한다. 실제 로그, 설치 경로가 들어간 설정, 개인정보, 캐시와 출력 파일을 저장소에 넣지 않는다.
