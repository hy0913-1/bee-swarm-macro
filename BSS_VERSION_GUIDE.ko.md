# 친구 PC 버전 맞추기

이 배포판에는 수정 가능한 Python 원본이 있습니다. EXE만 있는 파일이 아닙니다.
새 빌드의 실제 메모리 구조 데이터는 친구 PC의 버전을 확인한 뒤 별도로 검증해야 합니다.
현재 벌떼까지 확인한 기존 빌드는 `version-2c6fd5e09aaf4cfa`입니다. `version-a6be0dc9d0dd480e`의 공통 엔진·UI 읽기 데이터도 추가했으며, 이 빌드는 벌떼 퀘스트/실제 이동 검증은 아직 하지 않았습니다. 모든 새 버전을 자동 지원하는 것은 아닙니다.

## 사진의 a6be 빌드를 쓰는 기존 사용자

최신 UpdateOnly ZIP을 기존 폴더에 덮어쓴 뒤, Roblox를 한 개 실행하고 `07_현재버전_호환적용.bat`을 누르세요. 배포용 파일은 `version_imports`에 따로 들어 있어 기존 `compat_profiles` 파일을 ZIP 압축 해제로 덮지 않습니다. 적용 도구가 버전·UI 충돌·형식을 검사하고 기존 프로필을 백업한 다음 설치합니다. 02번 진단 후 실행창을 다시 열어 짧게 확인하세요. 전체 소스로 새 설치하는 경우에는 프로필이 기본 포함됩니다.

이 빌드의 물리 상태 3개는 옛 위치보다 8바이트 이동했습니다. JSON만 옛 코드에 복사하면 지원되지 않으므로 코드 업데이트도 함께 적용해야 합니다. 기존 빌드의 물리 구조는 유지하며, 다른 빌드에 이 변경을 자동 적용하지 않습니다.

## 친구가 할 일

1. 기존 매크로와 폰 연결을 중지하고 폴더를 백업합니다.
2. 기존 사용자는 UpdateOnly ZIP을 기존 폴더 안에 풉니다. 새 설치는 전체 소스 ZIP을 새 폴더에 풉니다.
3. 자신의 계정으로 벌떼에 접속하고 Roblox 창은 하나만 켭니다.
4. `06_버전관리.bat` 실행 → 현재 버전을 확인합니다. 알 필요 없이 자동 표시됩니다.
5. `진단 파일 저장`, `빈 호환 템플릿 저장`을 누릅니다. 버전을 감지할 수 없으면 Roblox가 실행 중인지 확인합니다.
6. 소스 폴더·진단 파일·템플릿을 코드를 수정할 제작자에게 전달합니다. 설정/기록은 필요에 맞게 빼고, 비밀번호·쿠키·라이선스는 전달하지 마세요.
7. 완성된 해당 버전의 JSON을 받으면 `호환 파일 선택·검사`로 파일과 빌드를 확인한 뒤 `검사한 파일 적용`을 누릅니다.
8. 매크로/폰 프로그램을 다시 열고 `02_버전_해상도_진단.bat`을 실행합니다. 판독 오류가 있으면 실행하지 말고 진단 결과를 확인합니다.

새 파일은 `compat_profiles/version-….json`에 저장됩니다. 기존 파일은 같은 폴더의 `backups`에 백업합니다.
설정·기존 UI 사용자 설정·라이선스·구매·제작·활동 기록은 이 도구가 변경하지 않습니다.
이름만 바꾼 옛 파일, 누락 필드, null, 문자열 주소, 잘못된 숫자, 다른 버전, 지원하지 않는 물리 구조는 적용을 거절합니다.
JSON에는 십진 정수를 사용합니다. `0x…`는 JSON 숫자 형식이 아닙니다.

## 소스를 수정하는 제작자가 볼 항목

- `bss_version_manager.py`: 버전 메타데이터 확인, 빈 템플릿, 데이터 검사·로컬 설치. 템플릿은 옛 주소를 복사하지 않습니다.
- `compat_profiles/version-….json`: `build`, `coordinates`, `leveling`, `ui`를 가진 빌드별 데이터.
- `ui`: `TextLabel`, `TextButton`, `TextBox`를 각각 검증합니다. `ui.TextLabel`은 `leveling.TextLabel.ContentText`와 같아야 합니다.
- `kl_coordinates.py`, `kl_compat_updates.py`: 구조/ABI 검사와 프로필 로더. 버전 검사를 삭제하거나 옛 숫자를 새 빌드명으로 등록하지 마세요.
- `bss_compat.py`: 기존 `bss_ui_profiles.json`의 사용자 설정을 우선하고, 빠진 값은 해당 빌드 프로필의 `ui`에서 읽습니다. 임의 다른 버전으로 폴백하지 않습니다.
- `bss_reader.py`: 벌떼 UI 읽기. 게임 자체 UI 구조가 바뀌었다면 JSON만으로 해결되지 않을 수 있습니다.
- `bss_pc_setup.py`: 읽기 진단과 해상도/DPI/입력 대기 설정. 1920×1080 전용 좌표를 작성할 필요는 없습니다.

기존 UI 값과 새 프로필 값이 충돌하면 설치를 중단합니다. 제작자가 두 파일을 비교한 후 사용자 UI 설정을 별도로 수정해야 합니다.
형식/숫자 범위/ABI 검사는 실제 메모리 주소가 정확하다는 보증이 아닙니다. 프로필 설치가 실제 게임 검증 완료로 표시되지 않도록 유지하세요.
외부 스크립트 다운로드·실행, 인젝터 설치, 버전 다운그레이드, 로그인 처리는 이 도구에 없습니다.

## 명령줄

```text
python -X utf8 bss_version_manager.py --status
python -X utf8 bss_version_manager.py --template new.template.json --build version-0123456789abcdef
python -X utf8 bss_version_manager.py --check completed.json --build version-0123456789abcdef
python -X utf8 bss_version_manager.py --install completed.json --build version-0123456789abcdef
python -X utf8 -m unittest test_bss_version_manager test_bss_sharing
```

예시 버전은 가짜입니다. 실제 버전으로 지정하고 실제 검증한 데이터만 사용하세요.
CLI의 `--install`은 로컬 호환 JSON 저장만 하고 매크로를 실행하지 않습니다.
