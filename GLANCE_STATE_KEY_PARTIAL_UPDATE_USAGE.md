<!-- { SESL.PARTIAL_UPDATE -->
# Glance State Key Partial Update 사용법

이 기능은 Glance State에 저장된 최신 값을 기존 AppWidget View에 부분 적용한다. 정상 partial 경로에서는 `AppWidgetSession`, `SessionWorker`, Compose Composition 및 Emittable Tree를 생성하지 않는다.

## 1. Partial 대상 등록

```kotlin
import androidx.datastore.preferences.core.floatPreferencesKey
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.glance.GlanceModifier
import androidx.glance.appwidget.ExperimentalGlancePartialUpdateApi
import androidx.glance.appwidget.LinearProgressIndicator
import androidx.glance.appwidget.partialUpdateKey
import androidx.glance.currentState
import androidx.glance.text.Text

val TemperatureKey = stringPreferencesKey("temperature")
val ProgressKey = floatPreferencesKey("progress")

@OptIn(ExperimentalGlancePartialUpdateApi::class)
@Composable
fun WidgetContent() {
    Text(
        text = currentState(TemperatureKey) ?: "--",
        modifier = GlanceModifier.partialUpdateKey(TemperatureKey),
    )

    LinearProgressIndicator(
        progress = currentState(ProgressKey) ?: 0f,
        modifier = GlanceModifier.partialUpdateKey(ProgressKey),
    )
}
```

State에는 컴포저블에서 추가 가공하지 않아도 되는 최종 표시 값을 저장한다.

```kotlin
// 권장
TemperatureKey = "21°C"

// V1 partial update에서 지원하지 않는 표현
RawTemperatureKey = 21
Text("${currentState(RawTemperatureKey)}°C")
```

## 2. State 저장 후 단일 위젯 갱신

```kotlin
@OptIn(ExperimentalGlancePartialUpdateApi::class)
suspend fun updateTemperature(
    context: Context,
    widget: MyWidget,
    glanceId: GlanceId,
    value: String,
) {
    updateAppWidgetState(context, glanceId) {
        it[TemperatureKey] = value
    }

    when (val result = widget.partialUpdate(context, glanceId, TemperatureKey)) {
        PartialUpdateResult.Updated -> Unit

        is PartialUpdateResult.RequiresFullUpdate -> {
            // 호출자가 명시적으로 결정한다.
            widget.update(context, glanceId)
        }

        is PartialUpdateResult.Skipped -> Unit
        is PartialUpdateResult.Failed -> Log.e("Widget", result.message.orEmpty())
    }
}
```

`partialUpdate()`는 full fallback을 자동 실행하지 않는다. Baseline이 없거나 호환되지 않으면 `RequiresFullUpdate`를 반환한다.

## 3. 여러 위젯 갱신

```kotlin
@OptIn(ExperimentalGlancePartialUpdateApi::class)
suspend fun updateEveryWidget(
    context: Context,
    widget: MyWidget,
    value: String,
) {
    val ids = GlanceAppWidgetManager(context).getGlanceIds(widget.javaClass)

    ids.forEach { id ->
        updateAppWidgetState(context, id) {
            it[TemperatureKey] = value
        }
    }

    val result = widget.partialUpdate(
        context,
        ids,
        TemperatureKey,
    )

    result.results
        .filterValues { it is PartialUpdateResult.RequiresFullUpdate }
        .keys
        .forEach { widget.update(context, it) }
}
```

동일 baseline과 동일 State 값을 가진 위젯은 내부적으로 `partiallyUpdateAppWidget(IntArray, RemoteViews)` 한 번으로 묶인다.

모든 위젯 ID를 직접 조회하지 않고 다음 API를 사용할 수도 있다.

```kotlin
widget.partialUpdateAll(
    context,
    TemperatureKey,
)
```

단, `partialUpdateAll()`은 각 위젯에 이미 저장된 State 값을 사용한다.

## 4. V1 지원 범위

| 대상 | State 값 | 지원 조건 |
|---|---|---|
| `Text.text` | `String` | API 23 이상 |
| `LinearProgressIndicator.progress` | `Float` 0.0~1.0 | API 23 이상 |
| `CheckBox.checked` | `Boolean` | API 31 이상 |
| `Switch.checked` | `Boolean` | API 31 이상 |

현재 제한:

- `SizeMode.Single` 우선 지원
- Responsive/Exact multi-size baseline은 full update 필요 결과 반환
- RemoteCompose backend 미지원
- 구조 변경, 조건부 노드 추가·삭제 미지원
- 클릭 lambda 및 Action 교체 미지원
- State 값의 Composable 내부 포맷 변환 미지원
- Custom `GlanceStateDefinition<T>` 미지원

## 5. Baseline 수명주기

Full update가 성공하면 Partial State Key와 실제 View ID가 영구 baseline에 저장된다.

```text
Full update
→ key, View ID, target type 저장
→ 이후 Session 없이 partial update 가능
```

다음 상황에서는 baseline이 삭제되거나 교체된다.

- 새로운 full update
- AppWidget 삭제
- 앱 패키지 교체
- error layout 적용
- 지원하지 않는 layout variant로 full update

## 6. 빌드

```powershell
cd F:\Workspace\AI\android
.\gradlew.bat :glance-appwidget:assembleRelease
```

결과:

```text
glance-appwidget\build\outputs\aar\glance-appwidget-release.aar
```
<!-- SESL.PARTIAL_UPDATE } -->
