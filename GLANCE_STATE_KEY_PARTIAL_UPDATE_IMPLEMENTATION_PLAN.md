# State Key 기반 AndroidX Glance Partial Update 구현 계획

## Session 비의존형 AppWidget 부분 갱신 API의 설계, 단계별 구현 및 검증 전략

### 문서 상태

- 대상 모듈: `androidx.glance:glance-appwidget`
- 선택한 API 방향: State Key 기반 partial update
- 상태: 구현 전 설계 계획
- 우선 지원 상태: `PreferencesGlanceStateDefinition`
- 기본 원칙: State에 저장된 최신 값을 UI의 source of truth로 사용

---

## 1. 목표

현재 Glance의 full update 경로는 위젯별 `AppWidgetSession`과 `SessionWorker`를 통해 Composition을 실행하고 전체 Emittable Tree를 `RemoteViews`로 번역한다. 본 계획은 구조가 변하지 않는 값 변경에 대해 이 경로를 거치지 않고 Android Framework의 `partiallyUpdateAppWidget()`을 직접 사용하는 기능을 추가하는 것을 목표로 한다.

목표 실행 흐름은 다음과 같다.

```text
State에 실제 표시 값 저장
→ partialUpdate(StateKey) 명시적 호출
→ 저장된 State와 full-update baseline 읽기
→ State Key에 대응하는 RemoteViews.Action 생성
→ 여러 AppWidget ID에 부분 갱신 적용
```

Partial update의 정상 경로에서는 다음 요소를 생성하지 않는다.

```text
AppWidgetSession
SessionWorker
WorkManager 작업
Compose Composition
Emittable Tree
전체 RemoteViews
```

---

## 2. 비목표

첫 번째 구현에서는 다음 기능을 목표로 하지 않는다.

- 임의의 Glance 컴포넌트 subtree 교체
- Compose Runtime의 자동 recomposition 결과 추적
- Row, Column, Box, LazyColumn 등의 구조 변경
- `addView()`와 `removeAllViews()` 기반 구조 partial update
- Composable 내부의 임의 계산을 partial 시점에 다시 실행
- Session에 등록되는 lambda action의 partial 교체
- 모든 `RemoteViews` API에 대한 즉시 지원
- 커스텀 `GlanceStateDefinition<T>`의 범용 selector 지원
- RemoteCompose backend의 초기 지원

지원되지 않는 변경은 full update 대상으로 분류한다.

---

## 3. 제안 API

### 3.1 Partial 대상 등록

State Key를 Glance 컴포넌트에 연결한다.

```kotlin
val TemperatureKey =
    stringPreferencesKey("temperature")

@Composable
fun Content() {
    Text(
        text = currentState(TemperatureKey) ?: "--",
        modifier = GlanceModifier.partialUpdateKey(
            TemperatureKey,
        ),
    )
}
```

초기 API는 실험적 기능임을 명시한다.

```kotlin
@ExperimentalGlancePartialUpdateApi
public fun GlanceModifier.partialUpdateKey(
    key: Preferences.Key<*>,
): GlanceModifier
```

내부 Modifier:

```kotlin
internal data class PartialUpdateKeyModifier(
    val keyName: String,
) : GlanceModifier.Element
```

State Key 객체 자체를 baseline에 직렬화하지 않고 안정적인 `key.name`을 저장한다.

### 3.2 단일 위젯 업데이트

```kotlin
updateAppWidgetState(context, glanceId) {
    it[TemperatureKey] = "21°C"
}

widget.partialUpdate(
    context,
    glanceId,
    TemperatureKey,
)
```

제안 signature:

```kotlin
@ExperimentalGlancePartialUpdateApi
public suspend fun GlanceAppWidget.partialUpdate(
    context: Context,
    glanceId: GlanceId,
    vararg keys: Preferences.Key<*>,
): PartialUpdateResult
```

### 3.3 여러 위젯 업데이트

```kotlin
widget.partialUpdate(
    context,
    glanceIds,
    TemperatureKey,
    ProgressKey,
)
```

제안 signature:

```kotlin
@ExperimentalGlancePartialUpdateApi
public suspend fun GlanceAppWidget.partialUpdate(
    context: Context,
    glanceIds: Collection<GlanceId>,
    vararg keys: Preferences.Key<*>,
): PartialUpdateBatchResult
```

### 3.4 모든 위젯 업데이트

```kotlin
widget.partialUpdateAll(
    context,
    TemperatureKey,
)
```

내부에서 기존 API를 재사용한다.

```kotlin
val glanceIds =
    GlanceAppWidgetManager(context).getGlanceIds(javaClass)

partialUpdate(context, glanceIds, *keys)
```

---

## 4. State 사용 계약

### 4.1 State에는 최종 표시 값을 저장한다

초기 버전에서는 partial update가 Composable을 실행하지 않으므로 State 값이 실제 View에 적용할 최종 값이어야 한다.

권장:

```kotlin
TemperatureTextKey = "21°C"
```

초기 버전에서 지원하지 않는 형태:

```kotlin
TemperatureValueKey = 21

Text(
    text = "${currentState(TemperatureValueKey)}°C",
    modifier = GlanceModifier.partialUpdateKey(
        TemperatureValueKey,
    ),
)
```

위 코드는 full composition 결과와 raw State 값이 다르다. 초기 구현에서는 문서와 runtime validation으로 최종 표시 값 저장을 요구한다.

### 4.2 State를 먼저 저장한다

호출 순서는 반드시 다음과 같아야 한다.

```text
State transaction 완료
→ partialUpdate() 호출
```

```kotlin
updateAppWidgetState(context, glanceId) {
    it[TemperatureKey] = value
}

widget.partialUpdate(context, glanceId, TemperatureKey)
```

Partial API는 호출 인자로 UI 값을 받지 않으며 저장된 최신 State만 사용한다.

---

## 5. V1 지원 대상

초기 지원 범위는 구조 변경이 없고 State 값과 Android View 속성의 대응이 명확한 컴포넌트로 제한한다.

| Glance 대상 | State 타입 | RemoteViews Action | V1 |
|---|---|---|---:|
| `Text.text` | `String` | `setTextViewText` | 지원 |
| `LinearProgressIndicator.progress` | `Float` | `setProgressBar` 변환 | 지원 |
| `CheckBox.checked` | `Boolean` | checked Action | 지원 |
| `Switch.checked` | `Boolean` | checked Action | 지원 |
| `RadioButton.checked` | `Boolean` | checked Action | 검토 후 지원 |
| `Image` resource | `Int` | `setImageViewResource` | 후속 |
| visibility modifier | `Boolean` 또는 명시 타입 | `setViewVisibility` | 후속 |
| Text style 전체 | 복합 값 | 여러 Action | 후속 |
| 클릭 Action | Action 객체 | click Action | 미지원 |
| 컨테이너 및 Lazy UI | 복합 구조 | 구조 Action | 미지원 |

V1의 성공 기준은 Text, progress, checked의 세 종류를 안정적으로 지원하는 것이다.

---

## 6. 내부 데이터 모델

### 6.1 Target 종류

```kotlin
internal enum class PartialTargetType {
    TEXT,
    LINEAR_PROGRESS,
    CHECK_BOX,
    SWITCH,
    RADIO_BUTTON,
}
```

### 6.2 Target baseline

```kotlin
internal data class PartialTargetBaseline(
    val stateKeyName: String,
    val viewId: Int,
    val targetType: PartialTargetType,
    val valueType: PartialValueType,
    val variantId: String,
)
```

Progress처럼 추가 메타데이터가 필요한 경우 target별 payload를 둔다.

```kotlin
internal sealed interface PartialTargetMetadata {
    data object None : PartialTargetMetadata

    data class Progress(
        val max: Int,
        val indeterminate: Boolean,
    ) : PartialTargetMetadata
}
```

### 6.3 Widget baseline

```kotlin
internal data class PartialUpdateBaseline(
    val appWidgetId: Int,
    val generation: Long,
    val layoutSignature: String,
    val layoutVariants: List<PartialLayoutVariant>,
    val targets: Map<String, List<PartialTargetBaseline>>,
    val libraryVersion: Int,
)
```

Glance가 size별 `RemoteViews`를 생성할 수 있으므로 하나의 key에 여러 layout variant의 target이 존재할 수 있다.

---

## 7. Baseline 생성

Baseline은 기존 full update translation 과정에서 수집한다.

### 7.1 Modifier 수집

각 Emittable의 modifier에서 `PartialUpdateKeyModifier`를 찾는다.

```kotlin
val partialKey =
    emittable.modifier
        .findModifier<PartialUpdateKeyModifier>()
        ?.keyName
```

### 7.2 TranslationContext 확장

`RemoteViewsTranslator.kt`의 `TranslationContext`에 baseline collector를 추가한다.

```kotlin
internal data class TranslationContext(
    // 기존 필드
    val partialTargetCollector: PartialTargetCollector? = null,
)
```

Translator가 실제 View ID를 결정한 시점에 등록한다.

```kotlin
partialTargetCollector?.register(
    stateKeyName = keyName,
    viewId = translatedViewId,
    targetType = targetType,
    layoutVariant = currentVariant,
)
```

### 7.3 중복 key 검증

같은 layout variant에 동일 key가 두 번 등록되면 빌드 또는 runtime 오류로 처리한다.

```text
동일 variant + 동일 key + 서로 다른 View
→ ambiguous target
→ baseline 생성 실패
→ full update는 계속 수행
→ partial 기능만 비활성화
```

여러 size variant에서 동일 key가 반복되는 것은 허용한다.

### 7.4 저장 시점

Full `updateAppWidget()` 호출이 성공한 뒤 baseline을 저장한다.

```text
전체 RemoteViews 생성
→ updateAppWidget() 성공
→ baseline 저장
```

Baseline 저장에 실패하면 full update 결과는 유지하되 partial 기능을 비활성화한다.

---

## 8. Baseline 저장소

### 8.1 POC 단계

첫 번째 실험에서는 메모리 저장소를 사용하여 translator와 partial engine을 검증한다.

```kotlin
internal interface PartialUpdateBaselineStore {
    suspend fun get(appWidgetId: Int): PartialUpdateBaseline?
    suspend fun put(baseline: PartialUpdateBaseline)
    suspend fun remove(appWidgetId: Int)
    suspend fun invalidate(appWidgetId: Int)
}
```

### 8.2 영구 저장 단계

기능 검증 후 protobuf와 DataStore 기반 저장소로 전환한다.

별도 저장소를 우선 권장한다.

```text
glance-partial-update-<appWidgetId>.pb
```

기존 `LayoutConfiguration`과 수명주기를 공유하되 schema와 migration은 분리한다. 안정화 이후 `LayoutProto.LayoutConfig` 통합 여부를 다시 검토한다.

### 8.3 삭제 및 무효화

다음 이벤트에서 baseline을 삭제하거나 무효화한다.

- AppWidget 삭제
- Provider 삭제
- 앱 패키지 교체
- Glance partial schema version 변경
- full update 결과에서 key 또는 layout signature 변경
- 위젯 복원 및 새 ID 할당

---

## 9. State-to-Action Adapter

공개 API에 `setText()` 등의 함수를 노출하지 않지만 내부적으로는 target 종류별 adapter가 필요하다.

```kotlin
internal interface PartialStateAdapter {
    fun supports(
        target: PartialTargetBaseline,
        value: Any,
    ): Boolean

    fun apply(
        remoteViews: RemoteViews,
        target: PartialTargetBaseline,
        value: Any,
    )
}
```

Text 예시:

```kotlin
internal object TextPartialStateAdapter :
    PartialStateAdapter {

    override fun apply(
        remoteViews: RemoteViews,
        target: PartialTargetBaseline,
        value: Any,
    ) {
        remoteViews.setTextViewText(
            target.viewId,
            value as String,
        )
    }
}
```

Progress 예시:

```kotlin
val progress = ((value as Float) * metadata.max)
    .roundToInt()
    .coerceIn(0, metadata.max)

remoteViews.setProgressBar(
    target.viewId,
    metadata.max,
    progress,
    metadata.indeterminate,
)
```

Adapter registry:

```kotlin
internal object PartialStateAdapterRegistry {
    fun adapterFor(
        targetType: PartialTargetType,
    ): PartialStateAdapter
}
```

---

## 10. Partial 실행 엔진

### 10.1 단일 위젯

```text
GlanceId 검증
→ Preferences State 로드
→ baseline 로드
→ 요청 key별 target 조회
→ 값 및 타입 검증
→ layout variant에 맞는 작은 RemoteViews 생성
→ Adapter로 Action 기록
→ partiallyUpdateAppWidget()
```

이 경로에서는 `GlanceAppWidget.update()` 또는 `getOrCreateAppWidgetSession()`을 호출하지 않는다.

### 10.2 여러 위젯

각 위젯에 대해 다음 결과를 계산한다.

```kotlin
internal data class PreparedPartialUpdate(
    val appWidgetId: Int,
    val compatibilitySignature: String,
    val actionSignature: String,
    val remoteViews: RemoteViews,
)
```

동일한 baseline과 동일한 State 값을 가진 업데이트는 하나의 배열 호출로 묶는다.

```text
compatibilitySignature 동일
+ actionSignature 동일
→ partiallyUpdateAppWidget(IntArray, RemoteViews)
```

값이 다른 위젯은 하나의 coroutine 안에서 ID별로 전송한다. 호출 횟수는 늘지만 SessionWorker는 만들지 않는다.

### 10.3 빈 요청

- Glance ID 목록이 비어 있으면 성공적인 no-op
- key 목록이 비어 있으면 `InvalidRequest`
- 중복 key는 한 번만 처리

---

## 11. 크기와 Layout Variant

위젯의 물리적 크기가 다른 것 자체는 실패 조건이 아니다. 각 variant에서 요청 key의 View ID와 타입이 호환되는지가 기준이다.

```text
Small: temperature → Text ID 100
Large: temperature → Text ID 100
→ 같은 Action 사용 가능
```

View ID가 다르면 variant별 partial `RemoteViews`를 구성하거나 호환 그룹을 분리한다.

초기 구현은 Glance full update가 만든 `RemoteViews` 표현과 동일한 variant 형태를 재구성할 수 있을 때만 partial을 허용한다.

```text
Single layout
→ 우선 지원

Portrait/Landscape pair
→ 각 variant target을 포함하는 partial RemoteViews 검증 후 지원

Responsive/Exact sized RemoteViews
→ 실기기 검증 후 단계적으로 지원

RemoteCompose backend
→ V1 미지원, full fallback
```

`onAppWidgetOptionsChanged()`에서는 새 full update가 발생하면 baseline을 다시 기록한다. 크기만 바뀌고 기존 baseline과 target이 그대로라면 이후 partial 요청을 계속 허용할 수 있다.

---

## 12. 실패 및 Fallback 정책

### 12.1 결과 모델

```kotlin
public sealed interface PartialUpdateResult {
    public data object Updated : PartialUpdateResult
    public data object NoChange : PartialUpdateResult
    public data class RequiresFullUpdate(
        val reason: Reason,
    ) : PartialUpdateResult
}
```

Batch 결과:

```kotlin
public data class PartialUpdateBatchResult(
    val updatedIds: Set<GlanceId>,
    val skippedIds: Map<GlanceId, Reason>,
    val fullUpdateRequiredIds: Map<GlanceId, Reason>,
)
```

### 12.2 자동 full update 여부

V1에서는 partial API 내부에서 자동으로 SessionWorker를 시작하지 않는 것을 기본 정책으로 한다. 실패 시 `RequiresFullUpdate`를 반환하여 호출자가 명시적으로 full update를 선택하게 한다.

```kotlin
val result = widget.partialUpdate(
    context,
    glanceId,
    TemperatureKey,
)

if (result is RequiresFullUpdate) {
    widget.update(context, glanceId)
}
```

이 정책은 partial API가 예기치 않게 위젯별 Worker를 생성하여 원래 목적을 훼손하는 것을 방지한다.

후속 편의 API로 명시적 fallback을 제공할 수 있다.

```kotlin
partialUpdate(
    context,
    glanceIds,
    keys = keys,
    fallback = PartialFallback.FullUpdate,
)
```

### 12.3 실패 이유

- `BaselineMissing`
- `BaselineIncompatible`
- `StateMissing`
- `StateTypeMismatch`
- `TargetMissing`
- `TargetAmbiguous`
- `UnsupportedTarget`
- `UnsupportedLayoutVariant`
- `RemoteComposeUnsupported`
- `FrameworkUpdateFailed`

---

## 13. 동시성 및 일관성

### 13.1 위젯별 잠금

Full update와 partial update가 동시에 실행되어 오래된 baseline으로 Action을 보내지 않도록 AppWidget ID별 잠금을 사용한다.

```text
ID 101 full update
↔ ID 101 partial update
→ 동일 mutex 또는 generation 검사
```

### 13.2 Generation 검증

Partial 준비 시작과 전송 직전에 baseline generation이 동일한지 확인한다.

```text
baseline generation 읽기
→ State 및 Action 준비
→ generation 재확인
→ 변경됐으면 RequiresFullUpdate
```

### 13.3 State 경쟁 조건

Partial API는 호출 시점의 저장된 State snapshot을 사용한다. 여러 State 변경이 연속으로 발생하면 마지막 값만 보내도록 coordinator에서 key와 위젯 ID를 합칠 수 있다.

---

## 14. 로그 및 관찰 가능성

실험 단계에서 다음 정보를 로그로 남긴다.

```text
appWidgetIds
요청 State Key
baseline generation
target type 및 View ID
생성 Action 수
배열 호출로 묶인 ID 수
fallback 또는 skip 이유
State 로드 시간
Action 생성 시간
Framework 호출 시간
```

Release build에서는 상세 로그를 제거하거나 debug flag로 제한한다.

---

## 15. 테스트 계획

### 15.1 Modifier 단위 테스트

- `partialUpdateKey()`가 modifier chain에 보존되는지
- 여러 modifier와 결합해도 key를 찾을 수 있는지
- 동일 컴포넌트에 여러 key를 지정했을 때 오류 처리

### 15.2 Baseline collector 테스트

- Text, progress, checkbox 및 switch target 등록
- 실제 번역 View ID 기록
- size variant별 target 기록
- 중복 key 탐지
- full update 후 baseline 교체
- key가 제거됐을 때 오래된 baseline 제거

### 15.3 Adapter 테스트

- String에서 Text Action 생성
- Float progress의 범위 변환
- Boolean checked Action 생성
- 타입 불일치 거부
- State 값 누락 처리

### 15.4 Partial engine 테스트

- SessionManager 호출이 발생하지 않음
- `updateAppWidget()` 대신 `partiallyUpdateAppWidget()` 호출
- 단일 ID 업데이트
- 여러 ID 동일 값 배열 호출
- 여러 ID 서로 다른 값 개별 호출
- baseline generation 경쟁 조건
- unsupported variant 결과

### 15.5 Full fallback 테스트

- baseline 없음
- layout signature 변경
- target 타입 변경
- key 삭제
- 앱 버전 변경
- RemoteCompose backend

### 15.6 기기 및 Launcher 통합 테스트

- Pixel Launcher
- AOSP Launcher
- 제조사 Launcher 한 종류 이상
- API 26, 31, 최신 API
- 위젯 재부팅 및 프로세스 재시작
- 앱 업데이트 후 baseline 무효화
- 서로 다른 크기의 위젯 동시 갱신

---

## 16. 성능 검증

Full update와 partial update를 동일한 UI와 State 변경으로 비교한다.

측정 항목:

- API 호출부터 Launcher 반영까지의 지연
- CPU 시간
- 전체 allocation
- 생성된 `RemoteViews` Parcel 크기
- Bitmap 전송량
- 생성된 Worker 수
- 활성 Session 수
- 여러 위젯 동시 업데이트 완료 시간
- 반복 partial update 후 AppWidgetService 캐시 크기

주요 시나리오:

```text
Text 하나 변경
Progress 하나 변경
Text + Progress 동시 변경
동일 값으로 위젯 10개 갱신
서로 다른 값으로 위젯 10개 갱신
프로세스 재시작 후 첫 partial update
크기가 다른 위젯 동시 갱신
```

---

## 17. 구현 순서

### Milestone 1: API와 메모리 baseline POC

- 실험 annotation 추가
- `partialUpdateKey(Preferences.Key<*>)` 추가
- Text target collector 구현
- 메모리 baseline 저장
- 단일 ID Text partial update
- Session이 생성되지 않는 테스트

완료 조건:

```text
Full update 1회
→ State 문자열 변경
→ partialUpdate(TemperatureKey)
→ setTextViewText Action만 전송
```

### Milestone 2: 영구 baseline

- protobuf schema 정의
- DataStore serializer 및 migration version 추가
- 프로세스 재시작 테스트
- 위젯 삭제 및 패키지 교체 시 정리

완료 조건:

```text
앱 프로세스 종료
→ 다시 시작
→ Session 없이 Text partial update 성공
```

### Milestone 3: Target adapter 확장

- LinearProgressIndicator
- CheckBox
- Switch
- 타입 검증 및 오류 결과

완료 조건:

```text
String, Float, Boolean State Key가
각 대상 Action으로 안정적으로 변환됨
```

### Milestone 4: 여러 위젯과 batch

- `Collection<GlanceId>` API
- `partialUpdateAll()`
- 동일 Action 그룹화
- 서로 다른 State 값 처리
- 위젯별 mutex와 generation 검사

완료 조건:

```text
동일 Receiver의 위젯 10개를
추가 SessionWorker 없이 갱신
```

### Milestone 5: Layout variant

- Single mode 안정화
- portrait/landscape 검증
- responsive/exact sized RemoteViews 검증
- 호환되지 않는 variant의 명시적 결과 처리

### Milestone 6: 통합·성능·문서화

- Launcher 통합 테스트
- benchmark 작성
- KDoc 및 migration guide
- 지원 컴포넌트 표 작성
- 실험 API 안정성 평가

---

## 18. 코드 변경 마커 규칙

Partial Update 기능을 위해 직접 수정하거나 추가하는 모든 코드 영역은 `SESL.PARTIAL_UPDATE` 주석 블록으로 표시한다. 함수, 클래스, import, 기존 로직 변경, 테스트 및 빌드 설정을 포함한다.

Kotlin, Java, Gradle Kotlin DSL 및 block comment를 지원하는 파일:

```kotlin
/* { SESL.PARTIAL_UPDATE */
public suspend fun GlanceAppWidget.partialUpdate(
    context: Context,
    glanceId: GlanceId,
    vararg keys: Preferences.Key<*>,
): PartialUpdateResult {
    // Implementation
}
/* SESL.PARTIAL_UPDATE } */
```

Import 추가도 별도로 식별한다.

```kotlin
/* { SESL.PARTIAL_UPDATE */
import androidx.datastore.preferences.core.Preferences
/* SESL.PARTIAL_UPDATE } */
```

XML:

```xml
<!-- { SESL.PARTIAL_UPDATE -->
<item name="partial_update_target" type="id" />
<!-- SESL.PARTIAL_UPDATE } -->
```

Markdown:

```markdown
<!-- { SESL.PARTIAL_UPDATE -->
Partial Update API documentation
<!-- SESL.PARTIAL_UPDATE } -->
```

한 줄만 변경하더라도 시작 및 종료 마커를 모두 사용한다.

```kotlin
/* { SESL.PARTIAL_UPDATE */
val partialTargetCollector: PartialTargetCollector? = null
/* SESL.PARTIAL_UPDATE } */
```

기존 코드를 교체하는 경우 새 로직 전체를 블록으로 감싼다. 삭제된 기존 코드는 주석으로 남기지 않고 Git diff로 확인한다.

```kotlin
/* { SESL.PARTIAL_UPDATE */
if (partialBaseline != null) {
    publishPartialUpdate(partialBaseline)
} else {
    return PartialUpdateResult.RequiresFullUpdate(
        Reason.BaselineMissing,
    )
}
/* SESL.PARTIAL_UPDATE } */
```

규칙:

1. 마커 문자열은 대소문자와 공백을 포함해 정확히 유지한다.
2. 시작 마커는 `/* { SESL.PARTIAL_UPDATE */`를 사용한다.
3. 종료 마커는 `/* SESL.PARTIAL_UPDATE } */`를 사용한다.
4. 중첩된 마커 블록은 만들지 않는다.
5. 서로 떨어진 수정 영역은 각각 독립된 마커 블록으로 표시한다.
6. 기존 upstream 코드를 불필요하게 큰 블록 안에 포함하지 않는다.
7. 생성된 빌드 산출물은 직접 수정하지 않으며 마커 대상에서도 제외한다.
8. 공개 함수명은 `partialUpdate()`로 통일한다.

수정 후 다음 명령으로 전체 변경 위치를 확인한다.

```powershell
rg -n "SESL\.PARTIAL_UPDATE" `
    glance `
    glance-appwidget `
    build.gradle.kts `
    settings.gradle.kts
```

리뷰 완료 조건:

```text
모든 Partial Update 수동 변경 영역에 시작/종료 마커 존재
시작 마커 수와 종료 마커 수가 동일
중첩된 마커 없음
마커 외부의 기능 관련 변경 없음
```

---

## 19. 예상 변경 파일

신규 파일 후보:

```text
glance-appwidget/src/main/java/androidx/glance/appwidget/
├─ PartialUpdate.kt
├─ PartialUpdateKey.kt
├─ PartialUpdateResult.kt
└─ partial/
   ├─ PartialUpdateBaseline.kt
   ├─ PartialUpdateBaselineStore.kt
   ├─ PartialTargetCollector.kt
   ├─ PartialStateAdapter.kt
   └─ PartialUpdateEngine.kt
```

수정 파일 후보:

```text
GlanceAppWidget.kt
RemoteViewsTranslator.kt
TranslationContext 관련 코드
TextTranslator.kt
LinearProgressIndicatorTranslator.kt
CompoundButtonTranslator.kt
WidgetLayout.kt 또는 별도 baseline proto
GlanceAppWidgetReceiver.kt
MyPackageReplacedReceiver.kt
```

테스트 파일 후보:

```text
PartialUpdateKeyTest.kt
PartialTargetCollectorTest.kt
PartialStateAdapterTest.kt
PartialUpdateEngineTest.kt
PartialUpdateIntegrationTest.kt
```

---

## 20. 구현 전 확정할 결정 사항

다음 항목을 Milestone 1 시작 전에 확정한다.

1. 공개 API가 `Preferences.Key<*>`를 직접 받을지 별도의 typed `PartialUpdateKey<T>`로 감쌀지
2. State 누락을 `NoChange`로 볼지 `RequiresFullUpdate`로 볼지
3. V1에서 동일 컴포넌트에 여러 partial key를 금지할지
4. Single 이외 SizeMode를 POC부터 포함할지
5. 결과 모델을 공개할지 내부 진단 정보로만 유지할지
6. 자동 full fallback을 별도 overload로 제공할지
7. Baseline 저장소를 기존 LayoutConfiguration에 통합할지 별도 proto로 둘지

권장 초기 결정:

```text
Preferences.Key 직접 사용
State 누락은 RequiresFullUpdate가 아닌 명시적 skip
컴포넌트당 key 하나
Single mode 우선
결과 모델 공개
자동 full fallback 없음
별도 baseline proto 사용
```

---

## 21. 최종 완료 기준

다음 조건을 모두 충족하면 State Key 기반 partial update의 첫 구현을 완료한 것으로 판단한다.

1. Full update가 State Key와 실제 View ID의 baseline을 저장한다.
2. State 값을 변경한 뒤 명시적 `partialUpdate(StateKey)`를 호출할 수 있다.
3. 정상 partial 경로에서 Session, Worker, Composition 및 Emittable Tree를 생성하지 않는다.
4. Text, progress 및 checked State를 지원한다.
5. 동일 변경을 여러 AppWidget ID에 배열 API로 전달할 수 있다.
6. 서로 다른 값을 가진 위젯도 하나의 실행 단위에서 처리한다.
7. 프로세스 재시작 후 저장된 baseline으로 partial update할 수 있다.
8. 구조 및 layout 불일치를 감지하고 안전하게 full update 필요 상태를 반환한다.
9. full update 대비 Parcel 크기, 실행 시간 및 Worker 수 감소를 측정한다.
10. 지원하지 않는 기능과 State 사용 계약이 API 문서에 명확히 기록된다.
11. 모든 Partial Update 수동 변경 영역을 `SESL.PARTIAL_UPDATE` 주석 블록으로 확인할 수 있다.

---

## 22. 권장 최종 구조

```text
Full update 경로
Compose
→ Emittable Tree
→ 전체 RemoteViews
→ updateAppWidget()
→ Partial baseline 저장

Partial update 경로
Glance State 읽기
→ State Key로 target 조회
→ target adapter로 Action 생성
→ partiallyUpdateAppWidget()

호환성 실패
PartialUpdateResult.RequiresFullUpdate
→ 호출자가 필요할 때 명시적으로 full update
```

이 계획은 State Key 기반 API를 Glance partial update의 중심으로 사용하고, `RemoteViews.Action` 방식은 내부 실행 엔진으로 한정한다. Glance Renderer 방식은 V1의 안정성과 성능이 검증된 뒤 별도 실험 기능으로 검토한다.
