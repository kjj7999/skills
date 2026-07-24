# 상태 기반 부분 갱신을 통한 AndroidX Glance AppWidget 업데이트 파이프라인 최적화

## API 설계 대안, 실행 모델 및 기대 효과에 관한 기술 검토

### 초록

AndroidX Glance는 선언형 UI와 상태 기반 렌더링을 AppWidget에 적용하지만, 상태의 일부만 변경되더라도 최종적으로 전체 `RemoteViews`를 다시 생성하고 `AppWidgetManager.updateAppWidget()`으로 전송한다. 또한 위젯 인스턴스별 `AppWidgetSession`과 `SessionWorker`를 사용하는 현재 구조는 하나의 앱이 여러 위젯을 동시에 갱신할 때 작업 수 증가, 스케줄 지연 및 시스템 취소 가능성이라는 부담을 가진다.

본 문서는 Glance에 `AppWidgetManager.partiallyUpdateAppWidget()` 기반의 부분 갱신 기능을 도입하는 목적과 실행 모델을 검토한다. 특히 직접 `RemoteViews.Action`을 지정하는 방식, 저장된 State Key를 사용하는 방식, Glance 컴포넌트 Renderer를 사용하는 방식의 세 가지 API를 비교한다. 또한 여러 위젯 일괄 갱신, 크기별 레이아웃 호환성, baseline 관리, Session 및 Emittable Tree의 필요 여부, 구조 변경 시 full update fallback 정책을 제안한다.

> 이 문서는 구현 완료 보고서가 아니라 설계 검토 및 구현 방향을 정의한 제안서이다.

---

## 1. 연구 배경

일반 AppWidget에서는 최초 full update 이후 작은 `RemoteViews`를 생성하여 일부 속성만 변경할 수 있다.

```kotlin
val views = RemoteViews(
    context.packageName,
    R.layout.widget,
).apply {
    setTextViewText(R.id.temperature, "21°C")
}

appWidgetManager.partiallyUpdateAppWidget(
    appWidgetIds,
    views,
)
```

Android Framework는 partial `RemoteViews`의 Action을 기존 full `RemoteViews`에 병합한다. 대부분의 setter Action은 동일한 View와 속성에 대한 이전 Action을 교체하며, 일부 구조 변경 명령은 누적된다.

반면 현재 Glance의 일반적인 갱신 과정은 다음과 같다.

```text
State 변경
→ GlanceAppWidget.update()
→ 위젯별 Session 확인 또는 생성
→ SessionWorker 실행
→ Compose recomposition
→ Emittable Tree 처리
→ 전체 RemoteViews 번역
→ AppWidgetManager.updateAppWidget()
```

Compose Runtime이 내부적으로 필요한 영역만 리컴포지션하더라도 Glance는 최종 단계에서 전체 Emittable Tree를 다시 처리하고 전체 `RemoteViews`를 생성한다.

---

## 2. 도입 목적

Glance partial update의 주요 목적은 다음과 같다.

1. 여러 위젯을 동시에 갱신할 때 위젯별 SessionWorker 생성을 줄인다.
2. 텍스트, 진행률, 이미지, visibility처럼 구조를 바꾸지 않는 변경에서 전체 Composition과 번역을 회피한다.
3. Binder를 통해 전달되는 `RemoteViews` Parcel 크기를 줄인다.
4. 런처가 전체 View 계층을 다시 적용하는 비용과 화면 깜빡임을 줄인다.
5. 동일한 변경을 여러 AppWidget ID에 배열 API로 한 번에 전달한다.
6. State를 실제 UI 값의 source of truth로 사용하도록 유도한다.
7. 변경 의도를 key 단위로 명시하여 로깅, 측정 및 최적화를 쉽게 만든다.

이 설계가 해결하려는 핵심 문제는 단순한 렌더링 속도뿐만 아니라 위젯 인스턴스 수에 따라 Session과 Worker가 증가하는 실행 모델이다.

---

## 3. 기본 원칙

### 3.1 Full update는 baseline을 생성한다

최초 위젯 생성, 구조 변경, 크기별 레이아웃 변경 및 복원 시에는 기존 Glance full update를 수행한다. 이 과정에서 partial update에 필요한 정보를 함께 저장한다.

```kotlin
data class PartialUpdateBaseline(
    val appWidgetId: Int,
    val layoutId: Int,
    val layoutSignature: String,
    val generation: Long,
    val targets: Map<String, PartialTarget>,
)

data class PartialTarget(
    val viewId: Int,
    val targetType: TargetType,
    val componentSchema: ComponentSchema,
)
```

Baseline에는 최소한 다음 정보가 필요하다.

- AppWidget ID
- 기준 레이아웃 ID
- Partial key와 실제 View ID의 매핑
- 대상 View 또는 Glance 컴포넌트 타입
- 레이아웃 및 컴포넌트 구조 signature
- 앱과 Glance 구현 버전
- Baseline generation

### 3.2 Partial update는 baseline을 소비한다

Partial update는 저장된 baseline을 읽어 작은 `RemoteViews`를 생성한다.

```text
Partial update 요청
→ baseline 조회
→ key의 View ID와 타입 조회
→ 필요한 Action만 생성
→ partiallyUpdateAppWidget()
```

### 3.3 안전하지 않으면 full update로 복귀한다

다음 조건에서는 partial update를 적용하지 않는다.

- Baseline이 없거나 무효화됨
- 요청한 key가 baseline에 없음
- 기존 컴포넌트와 새로운 컴포넌트의 schema가 다름
- 대상 View 타입이 변경됨
- 조건부 UI로 노드가 추가되거나 삭제됨
- 위젯 크기 변경으로 실제 레이아웃 구조가 달라짐
- 앱 또는 라이브러리 버전 변경으로 View ID 매핑을 신뢰할 수 없음

---

## 4. Partial Update API 설계 대안

### 4.1 방법 1: `RemoteViews.Action` 직접 지정

Glance는 key를 실제 View ID로 변환하고, 사용자는 Android `RemoteViews` API를 직접 호출한다.

```kotlin
widget.partialUpdate(context, glanceIds) {
    update("temperature") { viewId ->
        setTextViewText(viewId, "21°C")
    }

    update("progress") { viewId ->
        setProgressBar(viewId, 100, 70, false)
    }
}
```

예상 Scope는 다음과 같다.

```kotlin
interface PartialUpdateScope {
    fun update(
        key: String,
        block: RemoteViews.(@IdRes Int) -> Unit,
    )
}
```

#### 실행 특성

- `AppWidgetSession`: 불필요
- `SessionWorker`: 불필요
- Compose Composition: 불필요
- Emittable Tree: 불필요
- 저장된 baseline: 필요

#### 장점

- 세 방식 중 실행 비용이 가장 낮다.
- Android의 기존 및 향후 `RemoteViews` API를 별도 Glance wrapper 없이 사용할 수 있다.
- 생성되는 Action이 명확하고 디버깅하기 쉽다.
- 동일한 Action을 여러 위젯 ID에 바로 적용할 수 있다.

#### 단점

- Glance API에서 Android View와 `RemoteViews` 구현이 노출된다.
- State와 실제 표시 값이 서로 달라질 수 있다.
- 호출자가 UI 타입과 Action 호환성을 이해해야 한다.

이 방식은 공개 API 여부와 별개로 내부 partial update 엔진의 저수준 기반으로 유용하다.

---

### 4.2 방법 2: 저장된 State Key 기반 업데이트

Partial 대상 컴포넌트를 Glance State Key에 연결하고, partial update 호출 시 저장소의 최신 값을 직접 읽어 Action을 생성한다.

```kotlin
val TemperatureKey = stringPreferencesKey("temperature")

@Composable
fun WidgetContent() {
    Text(
        text = currentState(TemperatureKey) ?: "--",
        modifier = GlanceModifier.partialUpdateKey(TemperatureKey),
    )
}
```

업데이트 호출은 다음과 같다.

```kotlin
updateAppWidgetState(context, glanceId) {
    it[TemperatureKey] = "21°C"
}

widget.partialUpdate(
    context = context,
    glanceIds = glanceIds,
    keys = setOf(TemperatureKey),
)
```

내부 실행 과정은 다음과 같다.

```text
State 저장소에서 최신 값 읽기
→ baseline에서 State Key에 연결된 View ID와 대상 타입 조회
→ 대상 타입에 맞는 RemoteViews.Action 생성
→ partiallyUpdateAppWidget()
```

예를 들어 baseline이 `TemperatureKey → TEXT → View ID 123`을 저장했다면 Glance 내부 adapter가 `setTextViewText(123, value)`를 생성한다.

#### 실행 특성

- `AppWidgetSession`: 불필요
- `SessionWorker`: 불필요
- Compose Composition: 불필요
- Emittable Tree: 불필요
- 저장된 baseline과 State: 필요
- 컴포넌트 종류별 state-to-action adapter: 필요

#### 장점

- State가 UI의 명확한 source of truth가 된다.
- 사용자가 동일한 값을 State와 Action에 중복 전달하지 않는다.
- 프로세스 재시작 및 full update 이후에도 실제 표시 값을 복원할 수 있다.
- `System.currentTimeMillis()`처럼 컴포저블 실행 자체를 갱신 수단으로 사용하는 패턴을 줄인다.
- 방법 1과 유사한 실행 성능을 가지면서 Glance다운 API를 제공한다.

#### 단점

- State 값이 실제 View에 적용할 최종 표현 값이어야 한다.
- 다음처럼 State를 컴포저블에서 가공하면 Composition 없이 결과를 재현하기 어렵다.

```kotlin
val temperature = currentState(TemperatureKey) ?: 0
Text(text = "$temperature°C")
```

최초 구현에서는 `"21°C"`처럼 최종 표시 문자열을 State에 저장하도록 계약할 수 있다. 이후 typed target과 변환 함수를 지원할 수도 있다.

```kotlin
val TemperatureTarget = partialUpdateTarget(
    stateKey = TemperatureKey,
    transform = { value -> "$value°C" },
)
```

세 대안 중 성능, API 단순성 및 상태 일관성의 균형이 가장 좋은 방식이다.

---

### 4.3 방법 3: Glance 컴포넌트 Renderer 기반 업데이트

Partial update에서도 Glance 컴포넌트를 사용한다.

```kotlin
widget.partialUpdate(context, glanceIds, "temperature") {
    Text(
        text = "21°C",
        style = TextStyle(
            color = ColorProvider(Color.Red),
        ),
    )
}
```

그러나 임의의 `@Composable () -> Unit`은 full update에서 key에 연결된 컴포넌트와 다른 타입을 생성할 수 있다.

```text
Full:    key=temperature → Text
Partial: key=temperature → Image
```

일반 Composable 함수는 모두 `@Composable () -> Unit`이므로 Kotlin 타입 시스템만으로 이러한 불일치를 방지하기 어렵다.

#### Key 소유 Renderer

임의의 lambda를 매번 전달하는 대신 key가 renderer를 소유하도록 설계할 수 있다.

```kotlin
val TemperatureContent =
    partialContentKey<String>("temperature") { value ->
        Text(
            text = value,
            style = TextStyle(
                color = ColorProvider(Color.Red),
            ),
        )
    }
```

Full UI와 partial update 모두 동일한 renderer를 사용한다.

```kotlin
PartialContent(
    key = TemperatureContent,
    value = currentState(TemperatureStateKey) ?: "--",
)

widget.partialUpdate(
    context,
    glanceIds,
    TemperatureContent,
    value = "21°C",
)
```

동일 renderer도 값에 따라 `Text`와 `Image`를 조건부로 생성할 수 있으므로 런타임 schema 검사는 여전히 필요하다.

```text
기존 schema와 새 schema가 호환됨
→ 속성 Action 생성

schema가 다름
→ full update fallback
```

#### 실행 특성

- `AppWidgetSession`: 필수 아님
- `SessionWorker`: 필수 아님
- 작은 일회성 Compose Composition: 필요
- 작은 Emittable Tree: 필요
- schema 비교 및 partial translator: 필요

실행 과정은 다음과 같다.

```text
Renderer 실행
→ 일회성 Composition
→ 작은 Emittable Tree 생성
→ baseline schema와 비교
→ 호환되는 속성을 Action으로 변환
→ partiallyUpdateAppWidget()
→ Composition 종료
```

지속적인 effect, Session에 등록되는 lambda action 또는 장시간 상태 관찰까지 지원하려면 별도의 Session 처리가 필요할 수 있다. 최초 구현에서는 순수 UI와 속성 변경으로 범위를 제한하는 것이 안전하다.

#### 장점

- 기존 Glance 컴포넌트와 modifier 표현을 재사용한다.
- 스타일과 여러 속성을 하나의 선언형 블록으로 표현할 수 있다.
- Android `RemoteViews` 세부 구현을 감춘다.

#### 단점

- 방법 1과 2보다 무겁다.
- 컴포넌트 및 구조 호환성 검사가 필수다.
- 지원 컴포넌트별 partial translator가 필요하다.
- lambda action과 side effect의 수명주기가 복잡하다.

---

## 5. 세 가지 방식 비교

| 구분 | Action 직접 지정 | State Key 기반 | Glance Renderer 기반 |
|---|---|---|---|
| 공개 API의 Glance 친화성 | 낮음 | 높음 | 가장 높음 |
| SessionWorker | 불필요 | 불필요 | 불필요하게 설계 가능 |
| Compose 실행 | 없음 | 없음 | 작은 일회성 Composition |
| Emittable Tree | 없음 | 없음 | 작은 Tree 필요 |
| State 일관성 | 호출자 책임 | 가장 높음 | 설계에 따라 다름 |
| Android API 노출 | 있음 | 없음 | 없음 |
| 구현 난이도 | 낮음 | 중간 | 높음 |
| 컴포넌트 불일치 위험 | Action 타입 검사 | 낮음 | 높음, schema 검사 필요 |
| 예상 실행 비용 | 가장 낮음 | 매우 낮음 | 중간 |

권장 계층은 다음과 같다.

```text
저수준 엔진
RemoteViews.Action 방식
        ↑
State Key 방식
        ↑
Glance Renderer 방식
```

초기 구현은 Action 엔진과 baseline 저장소를 만든 뒤 State Key 방식을 공개 API의 중심으로 제공하는 것이 적절하다. Renderer 방식은 스타일과 복합 속성 지원이 필요할 때 확장할 수 있다.

---

## 6. 여러 위젯 인스턴스의 일괄 업데이트

동일한 GlanceAppWidget이 관리하는 ID는 다음과 같이 얻을 수 있다.

```kotlin
val glanceIds =
    GlanceAppWidgetManager(context).getGlanceIds(widget.javaClass)
```

Android 배열 API는 동일한 `RemoteViews`를 여러 ID에 적용한다.

```kotlin
appWidgetManager.partiallyUpdateAppWidget(
    appWidgetIds,
    remoteViews,
)
```

따라서 다음 조건이 같은 위젯끼리 그룹화할 수 있다.

- 요청 key의 View ID와 View 타입
- 호환되는 baseline
- 적용할 State 값 또는 Action 내용

```text
그룹 A: 같은 baseline + 같은 값
→ ID 배열 한 번 호출

그룹 B: 같은 baseline + 서로 다른 값
→ 하나의 작업 안에서 ID별 호출
```

ID별 호출이 필요하더라도 위젯별 SessionWorker를 만들지 않고 하나의 coordinator, coroutine 또는 Worker 안에서 처리할 수 있다.

---

## 7. 크기와 레이아웃 호환성

위젯 크기가 다르다는 사실 자체는 partial update를 막지 않는다. 중요한 조건은 요청한 대상이 실제 View 계층에 동일한 ID와 호환 가능한 타입으로 존재하는가이다.

```text
Small: temperature → TextView ID 100
Large: temperature → TextView ID 100
→ 동일 partial Action 적용 가능
```

다음과 같은 경우에는 그룹화 또는 full update가 필요하다.

```text
Small: temperature → TextView ID 100
Large: temperature → TextView ID 240

또는

Small: temperature → TextView
Large: temperature → ImageView
```

`onAppWidgetOptionsChanged()`가 호출됐다고 무조건 partial update를 금지할 필요는 없다. 크기 변경으로 key의 View ID, 타입 또는 구조가 변경됐는지를 기준으로 판단한다. 구조가 변경됐다면 새로운 full update로 baseline을 다시 생성한다.

---

## 8. Session과 Emittable Tree 요구사항

| 상황 | Session | Emittable Tree |
|---|---:|---:|
| 최초 full update | 필요 | 전체 Tree 필요 |
| 구조 변경 full update | 필요 | 전체 Tree 필요 |
| Action partial update | 불필요 | 불필요 |
| State Key partial update | 불필요 | 불필요 |
| Glance Renderer partial update | 필수 아님 | 작은 Tree 필요 |
| 기존 활성 Composition 기반 자동 diff | 필요 | 기존 Tree 필요 |

본 제안의 partial update API는 명시적으로 호출된다. Compose의 자동 리컴포지션을 업데이트 트리거로 사용하지 않으므로 Action 방식과 State Key 방식에서는 Session이 필요 없다.

---

## 9. 예상 장점

### 9.1 실행 및 스케줄링 비용 감소

- 위젯별 SessionWorker 생성 감소
- WorkManager 스케줄 지연 및 취소 위험 감소
- Session lock과 동시 실행 부담 감소
- 여러 ID를 하나의 실행 단위에서 처리

### 9.2 렌더링 비용 감소

- 전체 `provideGlance()` 실행 회피
- 전체 Composition 및 Emittable Tree 생성 회피
- 트리 정규화 및 SizeMode별 전체 번역 회피
- Renderer 방식에서도 작은 subtree만 구성

### 9.3 IPC 및 런처 비용 감소

- Binder Parcel 크기 감소
- 변경되지 않은 Bitmap 및 Action 재전송 방지
- 런처의 전체 `RemoteViews` 재적용 감소
- View 재생성, inflate 및 화면 깜빡임 감소 가능

### 9.4 상태 모델 개선

- State를 실제 표시 값의 source of truth로 사용
- 프로세스 재시작 후 복원 가능성 향상
- 강제 recomposition을 데이터 갱신 수단으로 사용하는 패턴 감소
- 변경된 key가 명시되어 로깅과 성능 측정이 쉬움

---

## 10. 위험 요소와 한계

1. Baseline과 런처의 실제 View 계층이 불일치할 수 있다.
2. 조건부 UI와 구조 변경은 안전한 partial update가 어렵다.
3. `addView()`, `removeAllViews()` 등의 누적형 Action은 반복 시 시스템 캐시를 증가시킬 수 있다.
4. State 값과 최종 UI 표현 사이에 복잡한 변환이 있으면 State Key 방식만으로 재현하기 어렵다.
5. Renderer 방식은 컴포넌트 schema 불일치와 lambda action 수명주기 문제가 있다.
6. Partial update 전에 full update가 한 번도 수행되지 않았다면 Android Framework가 요청을 무시한다.
7. 큰 Bitmap 자체를 변경하는 경우 Binder 비용 감소가 제한적이다.
8. 앱이 임의의 백그라운드 시점에 실행될 수 있다는 의미는 아니며, 호출자 측 실행 권한과 스케줄링 정책은 여전히 필요하다.

---

## 11. 권장 구현 단계

### 단계 1: Baseline 및 key 등록

- `GlanceModifier.partialUpdateKey(...)`
- Full translator에서 key, View ID, 타입 및 schema 기록
- 프로세스 재시작에도 유지되는 baseline 저장소
- 버전 및 layout signature 기반 무효화

### 단계 2: 저수준 Action 엔진

- 단일 및 여러 Glance ID 지원
- 호환 baseline별 그룹화
- `RemoteViews` 직접 Action 생성
- 실패 및 불일치 시 full update fallback

### 단계 3: State Key 기반 공개 API

- Preferences State Key 지원
- Text, progress, checked, visibility 등 기본 adapter 제공
- State 누락 및 타입 불일치 정책 정의
- 동일 값을 가진 여러 위젯의 배열 업데이트

### 단계 4: Glance Renderer 기반 실험 API

- 일회성 partial Composition
- 작은 Emittable Tree 생성
- Component schema 검증
- 지원 컴포넌트 범위 제한
- lambda action 및 effect 제한

### 단계 5: 측정과 안정화

- Full 대비 partial 실행 시간
- 생성된 Parcel 크기
- Worker와 Session 수
- CPU 시간 및 메모리
- 여러 위젯 동시 갱신 지연
- Launcher별 적용 결과
- 반복 partial update 후 시스템 캐시 및 메모리 변화

---

## 12. 결론

Glance partial update의 핵심 가치는 단순한 `RemoteViews` 최적화가 아니라 위젯별 SessionWorker, 전체 Composition 및 전체 번역에 의존하는 갱신 경로를 분리하는 데 있다.

세 방식 중 `RemoteViews.Action` 직접 지정 방식은 가장 단순하고 빠르며 내부 엔진에 적합하다. State Key 기반 방식은 Session과 Emittable Tree 없이 동작하면서도 State를 UI의 source of truth로 유지하므로 공개 API의 중심으로 가장 적합하다. Glance Renderer 방식은 가장 선언적이지만 작은 Composition, Emittable Tree 및 schema 검증이 필요하므로 선택적 상위 API로 검토하는 것이 합리적이다.

권장 최종 구조는 다음과 같다.

```text
Full Glance update
→ 전체 UI 생성
→ partial baseline 저장

State 변경
→ 실제 값을 State에 저장
→ partialUpdate(stateKey)
→ 작은 RemoteViews.Action 생성
→ 여러 위젯에 일괄 적용

구조 또는 schema 변경
→ full update fallback
→ 새로운 baseline 저장
```

이 구조는 Glance의 선언형 상태 모델을 유지하면서 일반 AppWidget의 효율적인 partial update 기능을 결합한다.

---

## 참고 자료

- [Android AppWidget 고급 업데이트 가이드](https://developer.android.com/develop/ui/views/appwidgets/advanced)
- [AppWidgetManager API](https://developer.android.com/reference/android/appwidget/AppWidgetManager)
- [AOSP RemoteViews 구현](https://android.googlesource.com/platform/frameworks/base/+/master/core/java/android/widget/RemoteViews.java)
- [AOSP AppWidgetServiceImpl 구현](https://android.googlesource.com/platform/frameworks/base/+/master/services/appwidget/java/com/android/server/appwidget/AppWidgetServiceImpl.java)
- [AndroidX Glance 릴리스 정보](https://developer.android.com/jetpack/androidx/releases/glance)
