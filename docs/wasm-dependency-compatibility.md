# Pinned Wasm dependency compatibility

**Scope:** an isolated `wasmJs` compile investigation of the dependency and
plugin versions already pinned by this repository. It is not Web target
enablement, a product build, or a browser-runtime certification.

**Baseline inspected:** `99a7ca98fbb84cc4d082cd31486fc80da4fe9c4c`.
**Pins inspected:** Gradle 8.14.3, JDK 21.0.10, Kotlin/KSP/serialization/
Compose compiler 2.3.0, Compose Multiplatform 1.10.0, Ktor 3.4.1,
Ktorfit 2.7.3, Koin 4.0.2, multiplatform-settings 1.3.0,
coroutines 1.10.2, kotlinx.serialization 1.10.0, kotlinx-datetime 0.6.2,
and JetBrains lifecycle 2.9.6. Versions are read from the repository wrapper,
version catalog, plugin declarations, and production module build files.

## Result

Every isolated required compile probe passed after a clean, forced rebuild.
The Ktorfit probe applies KSP 2.3.0 and Ktorfit 2.7.3, invokes the same
`Ktorfit.create<ProbeApi>()` pattern used by `meetings-sdk`, generates
`_ProbeApiImpl.kt`, and confirms that generated file is among the
`compileKotlinWasmJs` inputs. An earlier draft of the fixture called a
generated extension name directly; that was not the production API pattern
and is not evidence of a pinned-library incompatibility.

| Probe | Wasm compile result | Evidence boundary |
| --- | --- | --- |
| Kotlin/toolchain | Passed | Nonempty common source consumes serialization, coroutines, datetime, compiler serialization generation, and the convention-added `androidx.annotation:annotation:1.9.1` API. |
| Ktor | Passed | Configures the pinned Ktor client, CIO engine, JSON content negotiation, bearer token callback, and logging with authorization-header sanitization. No request is sent. |
| Ktorfit/KSP | Passed | Real KSP processor output and generated factory compile input are verified; fixture uses the production generic factory pattern. |
| Settings | Passed | Resolves and compiles core `Settings()`/write use; the Wasm test variant also resolves. No browser storage is executed. |
| DI/lifecycle | Passed | Compiles Koin service registration and retrieval using `koinApplication`, plus the Koin ViewModel DSL/Compose and pinned lifecycle APIs. No application services are initialized. |
| Compose/resources | Passed | Consumes runtime, foundation, Material3, UI, resource accessor generation, and a fixture resource. No UI is rendered. |

The results certify only these small source fixtures and the exact resolved
graphs reported below. They do not prove the production `meetings-sdk`,
`core:uikit`, or `composeApp` Wasm compilations; the current production
conventions do not register `wasmJs`. There is no Wasm `TokenStorage` actual or
Wasm `createHttpClientEngine` actual. Full target integration must address
those source-set contracts in its own approved scope.

No dependency replacement or production version change is indicated by these
compile probes. They make no decision about a separate architectural
comparison of Ktorfit with direct Ktor APIs. No API/backend/authentication
contract, production target, source, or runtime behavior was changed.

## Production inventory

The inventory is based on `gradle/libs.versions.toml`,
`meetings-sdk/build.gradle.kts`, `core/uikit/build.gradle.kts`,
`composeApp/build.gradle.kts`, the `kmp.library.*` and Compose conventions,
and usages under their `commonMain` source sets.

| Consumer/source set | Pinned direct libraries and plugins reached by common code |
| --- | --- |
| `meetings-sdk:commonMain` | `io.ktor:ktor-client-core`, `ktor-client-content-negotiation`, `ktor-client-auth`, `ktor-client-logging`, and `ktor-serialization-kotlinx-json` **3.4.1**; `de.jensklingenberg.ktorfit:ktorfit-lib-light` and Gradle plugin **2.7.3**; `com.russhwolf:multiplatform-settings` and `multiplatform-settings-no-arg` **1.3.0**; `io.insert-koin:koin-core` **4.0.2**. The module also applies Kotlin serialization **2.3.0** and KSP **2.3.0**. |
| `meetings-sdk` conventions | Common code receives `org.jetbrains.kotlinx:kotlinx-coroutines-core` **1.10.2**, `kotlinx-serialization-json` **1.10.0**, `kotlinx-datetime` **0.6.2**, and `androidx.annotation:annotation` **1.9.1** from `kmp.library.base`. JVM uses `io.ktor:ktor-client-okhttp` **3.4.1** and iOS uses `io.ktor:ktor-client-darwin` **3.4.1** in platform source sets; neither is a common dependency or Wasm implementation. |
| `meetings-sdk:commonTest` | `org.jetbrains.kotlin:kotlin-test` **2.3.0**, coroutines core **1.10.2**, and multiplatform-settings-test **1.3.0**. The Wasm test dependency variant was explicitly resolved. |
| `core:uikit:commonMain` | Compose runtime, foundation, UI **1.10.0**; Material3 **1.10.0-alpha05**; project dependency `meetings-sdk`. Its Compose convention adds `org.jetbrains.compose.components:components-resources` **1.10.0** and the Compose compiler plugin **2.3.0**. |
| `core:uikit:desktopTest` | Desktop-only `kotlin-test` and `kotlin-test-junit` **2.3.0**. |
| `composeApp:commonMain` | Koin core, `koin-compose`, and `koin-compose-viewmodel` **4.0.2**; `org.jetbrains.androidx.lifecycle:lifecycle-viewmodel`, `lifecycle-viewmodel-compose`, and `lifecycle-runtime-compose` **2.9.6**; project dependency `core:uikit`. The module also applies Compose Hot Reload Gradle plugin **1.0.0** (tooling, not common runtime code). |
| `composeApp:commonTest` | `org.jetbrains.kotlin:kotlin-test` **2.3.0**. |
| Plugins / build toolchain | Kotlin Multiplatform and serialization **2.3.0**; Kotlin Compose compiler **2.3.0**; Compose Multiplatform Gradle plugin **1.10.0**; KSP **2.3.0**; Ktorfit Gradle plugin **2.7.3**; Gradle wrapper **8.14.3**; AGP **8.11.2** for Android builds. The isolated probes use JDK **21.0.10**. |

No actual Coil or Paging imports/usages, version-catalog aliases, Gradle plugin
or dependency declarations were found in tracked Kotlin, Gradle Kotlin, and
version-catalog files. A comment mention is not an integration. Neither library
was added to the probes.

## Resolved Wasm variants and version skew

Gradle `dependencies --configuration wasmJsCompileClasspath` reports published
Wasm variants for the direct common dependencies used by each probe:

- Ktor 3.4.1 selects `ktor-client-core-wasm-js`,
  `ktor-client-cio-wasm-js`, `ktor-client-content-negotiation-wasm-js`,
  `ktor-client-auth-wasm-js`, `ktor-client-logging-wasm-js`, and the Ktor
  kotlinx-serialization Wasm variants.
- Ktorfit 2.7.3 selects `ktorfit-lib-light-wasm-js` and
  `ktorfit-annotations-wasm-js`; its `kspWasmJs` processor configuration
  resolves `de.jensklingenberg.ktorfit:ktorfit-ksp:2.7.3`.
- Settings 1.3.0 selects `multiplatform-settings-wasm-js`,
  `multiplatform-settings-no-arg-wasm-js`, and
  `multiplatform-settings-test-wasm-js`.
- `androidx.annotation:annotation:1.9.1`, added by `kmp.library.base`, selects
  the published `annotation-wasm-js` variant. The toolchain fixture compiles
  the common `@VisibleForTesting` API against that selected variant; Android
  resource-only `@StringRes` is not claimed as common API support.
- Koin 4.0.2 selects `koin-core-wasm-js`, `koin-compose-wasm-js`,
  `koin-compose-viewmodel-wasm-js`, and `koin-core-viewmodel-wasm-js`.
- Compose 1.10.0 and Material3 1.10.0-alpha05 resolve their `wasm-js`
  artifacts, including `components-resources-wasmJs`. Lifecycle 2.9.6 resolves
  Wasm variants for the JetBrains lifecycle artifacts.

The passing compile classpaths are not version-uniform. Gradle selected
`org.jetbrains.kotlin:kotlin-stdlib:2.3.20-RC3` on the Wasm compile classpaths
after conflict resolution among requests including 2.3.0, 2.2.0, and 2.1.0;
the Kotlin Gradle/compiler plugin pin remains 2.3.0. Compose artifacts also
carry older transitive requests: Material3 requests Compose foundation and
related artifacts at 1.9.3, while direct Compose 1.10.0 dependencies win for
foundation/runtime/UI; `material-ripple-wasm-js` remains 1.9.3. Koin Compose
requests older Compose and lifecycle versions that resolve to the direct
Compose 1.10.0 and lifecycle 2.9.6 pins. These exact resolved graphs compiled
in the isolated probes. They are compatibility observations to recheck when
the actual production modules register Wasm, not blanket proof that every
combination is risk-free.

## Version-specific primary sources

Upstream release/tag references were resolved to immutable source commits on
November 28, 2026. The local compile and Gradle module-variant reports above
are the evidence for the actual pin/variant combination; release notes alone
are not treated as a compile result.

- Kotlin 2.3.0: [JetBrains/Kotlin pinned source](https://github.com/JetBrains/kotlin/tree/f95cb2f7693a15966fd8fd9b1d78d440545e7b66).
- AndroidX annotation 1.9.1: [published versioned module metadata](https://dl.google.com/dl/android/maven2/androidx/annotation/annotation/1.9.1/annotation-1.9.1.module), redirecting Wasm JS to `annotation-wasm-js:1.9.1`.
- Compose Multiplatform 1.10.0: [JetBrains/compose-multiplatform pinned source](https://github.com/JetBrains/compose-multiplatform/tree/ed8a2c17d831b223409a21bf9e17a82d05208d81); [runtime module metadata](https://repo.maven.apache.org/maven2/org/jetbrains/compose/runtime/runtime/1.10.0/runtime-1.10.0.module); [Material3 module metadata](https://repo.maven.apache.org/maven2/org/jetbrains/compose/material3/material3/1.10.0-alpha05/material3-1.10.0-alpha05.module); [resources module metadata](https://repo.maven.apache.org/maven2/org/jetbrains/compose/components/components-resources/1.10.0/components-resources-1.10.0.module).
- Ktor 3.4.1: [ktorio/ktor pinned source](https://github.com/ktorio/ktor/tree/c6c1a5c9b28ab73c447f1edb774dc8188b88172d); [published CIO 3.4.1 module metadata](https://repo.maven.apache.org/maven2/io/ktor/ktor-client-cio/3.4.1/ktor-client-cio-3.4.1.module).
- Ktorfit 2.7.3: [Foso/Ktorfit pinned source](https://github.com/Foso/Ktorfit/tree/0b545500e4de9bab4230740f491190b8ce6745e0); [published Ktorfit 2.7.3 Wasm module metadata](https://repo.maven.apache.org/maven2/de/jensklingenberg/ktorfit/ktorfit-lib-light/2.7.3/ktorfit-lib-light-2.7.3.module).
- KSP 2.3.0: [google/ksp pinned source](https://github.com/google/ksp/tree/15a88032c5782c58c81309ec07e19000758af531).
- multiplatform-settings 1.3.0: [russhwolf/multiplatform-settings pinned source](https://github.com/russhwolf/multiplatform-settings/tree/a52f0a160f37b4cf02823968c8dccadb505349f4); [published core 1.3.0 module metadata](https://repo.maven.apache.org/maven2/com/russhwolf/multiplatform-settings/1.3.0/multiplatform-settings-1.3.0.module).
- Koin 4.0.2: [InsertKoinIO/koin pinned source](https://github.com/InsertKoinIO/koin/tree/a96c27747f71f3c9b02ffa1fefd2c428fc29510c); [core module metadata](https://repo.maven.apache.org/maven2/io/insert-koin/koin-core/4.0.2/koin-core-4.0.2.module); [Compose ViewModel module metadata](https://repo.maven.apache.org/maven2/io/insert-koin/koin-compose-viewmodel/4.0.2/koin-compose-viewmodel-4.0.2.module).
- Coroutines 1.10.2: [Kotlin/kotlinx.coroutines pinned source](https://github.com/Kotlin/kotlinx.coroutines/tree/5f8900478a8e20c073145b1608fbc71fe3d7378b); [core module metadata](https://repo.maven.apache.org/maven2/org/jetbrains/kotlinx/kotlinx-coroutines-core/1.10.2/kotlinx-coroutines-core-1.10.2.module).
- kotlinx-datetime 0.6.2: [Kotlin/kotlinx-datetime pinned source](https://github.com/Kotlin/kotlinx-datetime/tree/e69f92fbf51866459be6b12710784a45c1063483); [module metadata](https://repo.maven.apache.org/maven2/org/jetbrains/kotlinx/kotlinx-datetime/0.6.2/kotlinx-datetime-0.6.2.module).
- kotlinx.serialization JSON 1.10.0: [module metadata](https://repo.maven.apache.org/maven2/org/jetbrains/kotlinx/kotlinx-serialization-json/1.10.0/kotlinx-serialization-json-1.10.0.module).
- JetBrains lifecycle 2.9.6: [ViewModel module metadata](https://repo.maven.apache.org/maven2/org/jetbrains/androidx/lifecycle/lifecycle-viewmodel/2.9.6/lifecycle-viewmodel-2.9.6.module).

## Acceptance mapping

- **A1:** the production inventory lists pinned common dependencies/plugins,
  conventions and test dependencies; the compile graphs identify Wasm variants,
  and Coil/Paging are explicitly absent.
- **A2:** all six API-consuming Wasm compiles pass; Ktorfit generation and
  inclusion of the generated implementation in compile inputs are verified.
  Complete fixture files and commands are below.
- **A3:** all mandatory probes are classified compile-supported at fixture
  scope; no mandatory probe remains unresolved. Full production consumer and
  runtime compatibility are explicitly unclaimed.
- **A4:** no dependency incompatibility was demonstrated; no replacement or
  version remedy is indicated or adopted.
- **A5:** the sanitized reproduction, source identity, and evidence are
  documented. The only product-tree change is this document; product runtime
  and build gates are not applicable, not passed.

## Reproduction

Use a clean checkout of this repository, JDK 21, the checked-in Gradle wrapper,
and a writable temporary directory outside the checkout for the probe files.
Place the files listed in the appendix at the matching relative paths beneath
`$PROBES`. They are deliberately separate Gradle projects/modules so one
dependency failure cannot mask another. Pass the catalog path explicitly:

```sh
ROOT="$(git rev-parse --show-toplevel)"
PROBES="/absolute/path/to/temporary/meetingsmp-wasm-probes"
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" tasks --all
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :toolchain:clean
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :toolchain:compileKotlinWasmJs --rerun-tasks --stacktrace
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :ktor:clean
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :ktor:compileKotlinWasmJs --rerun-tasks --stacktrace
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :ktorfit:clean
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :ktorfit:compileKotlinWasmJs --rerun-tasks --stacktrace --info
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :ktorfit:wasmCompileSourceInventory
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :settings:clean
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :settings:compileKotlinWasmJs --rerun-tasks --stacktrace
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :di:clean
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :di:compileKotlinWasmJs --rerun-tasks --stacktrace
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :compose:clean
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :compose:compileKotlinWasmJs --rerun-tasks --stacktrace
```

Inspect the compile graphs and generator configuration separately:

```sh
for module in toolchain ktor ktorfit settings di compose; do
  ./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" ":$module:dependencies" --configuration wasmJsCompileClasspath
done
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :ktorfit:dependencies --configuration kspWasmJs
./gradlew -p "$PROBES" -PcatalogPath="$ROOT/gradle/libs.versions.toml" :settings:dependencies --configuration wasmJsTestCompileClasspath
```

`wasmCompileSourceInventory` must list both `Probe.kt` and the KSP-generated
`_ProbeApiImpl.kt` from the Wasm output directory. The fixture uses only
`example.invalid`; it performs no network operation and contains no secret or
real endpoint.

### Probe files

`settings.gradle.kts`

```kotlin
pluginManagement {
    includeBuild("conventions")
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositories {
        google()
        mavenCentral()
    }
    versionCatalogs {
        create("libs") {
            from(files(providers.gradleProperty("catalogPath").get()))
        }
    }
}

rootProject.name = "meetingsmp-wasm-probes"
include(":toolchain", ":ktor", ":ktorfit", ":settings", ":di", ":compose")
```

`build.gradle.kts`

```kotlin
plugins {
    alias(libs.plugins.jetbrains.kotlin.serialization) apply false
    alias(libs.plugins.jetbrains.compose.multiplatform) apply false
    alias(libs.plugins.jetbrains.compose.compiler) apply false
    alias(libs.plugins.google.ksp) apply false
    alias(libs.plugins.ktorfit) apply false
}
```

`conventions/settings.gradle.kts`

```kotlin
rootProject.name = "wasm-probe-conventions"
```

`conventions/build.gradle.kts`

```kotlin
plugins {
    `kotlin-dsl`
}

repositories {
    gradlePluginPortal()
    mavenCentral()
}

dependencies {
    implementation("org.jetbrains.kotlin:kotlin-gradle-plugin:2.3.0")
}
```

`conventions/src/main/kotlin/wasm.probe.base.gradle.kts`

```kotlin
import org.jetbrains.kotlin.gradle.ExperimentalWasmDsl

plugins {
    id("org.jetbrains.kotlin.multiplatform")
}

@OptIn(ExperimentalWasmDsl::class)
kotlin {
    wasmJs {
        browser()
    }
}
```

`toolchain/build.gradle.kts`

```kotlin
plugins {
    id("wasm.probe.base")
    alias(libs.plugins.jetbrains.kotlin.serialization)
}

kotlin {
    sourceSets {
        commonMain.dependencies {
            implementation(libs.kotlinx.serialization.json)
            implementation(libs.kotlinx.coroutines.core)
            implementation(libs.kotlinx.datetime)
            implementation("androidx.annotation:annotation:1.9.1")
        }
    }
}
```

`toolchain/src/commonMain/kotlin/Probe.kt`

```kotlin
package probe.toolchain

import androidx.annotation.VisibleForTesting
import kotlinx.datetime.Clock
import kotlinx.coroutines.delay
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

@Serializable
data class Payload(val label: String, val epochMillis: Long)

@VisibleForTesting
const val PROBE_ANNOTATION_API: Int = 1

suspend fun toolchainProbe(): String {
    delay(1)
    return Json.encodeToString(Payload("wasm", Clock.System.now().toEpochMilliseconds()))
}
```

`ktor/build.gradle.kts`

```kotlin
plugins {
    id("wasm.probe.base")
    alias(libs.plugins.jetbrains.kotlin.serialization)
}

kotlin {
    sourceSets {
        commonMain.dependencies {
            implementation(libs.ktor.client.core)
            implementation(libs.ktor.client.contentNegotiation)
            implementation(libs.ktor.client.auth)
            implementation(libs.ktor.client.logging)
            implementation(libs.ktor.client.engine.cio)
            implementation(libs.ktor.serialization.kotlinx.json)
            implementation(libs.kotlinx.serialization.json)
        }
    }
}
```

`ktor/src/commonMain/kotlin/Probe.kt`

```kotlin
package probe.ktor

import io.ktor.client.HttpClient
import io.ktor.client.engine.cio.CIO
import io.ktor.client.plugins.auth.Auth
import io.ktor.client.plugins.auth.providers.BearerTokens
import io.ktor.client.plugins.auth.providers.bearer
import io.ktor.client.plugins.contentnegotiation.ContentNegotiation
import io.ktor.client.plugins.logging.LogLevel
import io.ktor.client.plugins.logging.Logging
import io.ktor.http.HttpHeaders
import io.ktor.serialization.kotlinx.json.json
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

@Serializable
data class ResponsePayload(val value: String)

fun configuredClient(): HttpClient = HttpClient(CIO) {
    install(ContentNegotiation) { json(Json { ignoreUnknownKeys = true }) }
    install(Auth) {
        bearer {
            loadTokens { BearerTokens("fixture-access", "fixture-refresh") }
            refreshTokens { BearerTokens("fixture-refreshed", "fixture-refresh") }
            sendWithoutRequest { request -> request.url.host == "example.invalid" }
        }
    }
    install(Logging) {
        level = LogLevel.BODY
        sanitizeHeader { header -> header == HttpHeaders.Authorization }
    }
}

fun closeConfiguredClient() {
    configuredClient().close()
}
```

The bearer token strings are inert fixture literals, the request host is the
reserved `example.invalid`, and no request is issued. The close helper is a
compile-time lifecycle probe; the fixture functions are not executed by the
compile task.

`ktorfit/build.gradle.kts`

```kotlin
plugins {
    id("wasm.probe.base")
    alias(libs.plugins.jetbrains.kotlin.serialization)
    alias(libs.plugins.google.ksp)
    alias(libs.plugins.ktorfit)
}

tasks.register("wasmCompileSourceInventory") {
    dependsOn("kspKotlinWasmJs")
    doLast {
        val sources = tasks.named("compileKotlinWasmJs").get().inputs.files.files
        sources
            .filter { it.name.endsWith(".kt") && (it.name == "Probe.kt" || it.name == "_ProbeApiImpl.kt") }
            .sortedBy { it.absolutePath }
            .forEach { println("KOTLIN_SOURCE_INPUT=${it.absolutePath}") }
    }
}

kotlin {
    sourceSets {
        commonMain.dependencies {
            implementation(libs.ktor.client.core)
            implementation(libs.ktor.client.engine.cio)
            implementation(libs.ktorfit)
            implementation(libs.kotlinx.serialization.json)
        }
    }
    sourceSets.getByName("wasmJsMain").kotlin.srcDir(
        layout.buildDirectory.dir("generated/ksp/wasmJs/wasmJsMain/kotlin"),
    )
}
```

`ktorfit/src/commonMain/kotlin/Probe.kt`

```kotlin
package probe.ktorfit

import de.jensklingenberg.ktorfit.Ktorfit
import de.jensklingenberg.ktorfit.http.GET
import io.ktor.client.HttpClient
import io.ktor.client.engine.cio.CIO
import kotlinx.serialization.Serializable

@Serializable
data class ProbeDto(val result: String)

interface ProbeApi {
    @GET("probe")
    suspend fun getProbe(): ProbeDto
}

fun generatedApiFactory(): ProbeApi =
    Ktorfit.Builder()
        .httpClient(HttpClient(CIO))
        .baseUrl("https://example.invalid/")
        .build()
        .create<ProbeApi>()
```

`settings/build.gradle.kts`

```kotlin
plugins {
    id("wasm.probe.base")
}

kotlin {
    sourceSets {
        commonMain.dependencies {
            implementation(libs.multiplatform.settings)
            implementation(libs.multiplatform.settings.no.arg)
        }
        commonTest.dependencies {
            implementation(libs.multiplatform.settings.test)
        }
    }
}
```

`settings/src/commonMain/kotlin/Probe.kt`

```kotlin
package probe.settings

import com.russhwolf.settings.Settings
import com.russhwolf.settings.set

fun settingsProbe(): Settings = Settings().also { it["probe"] = "wasm" }
```

`di/build.gradle.kts`

```kotlin
plugins {
    id("wasm.probe.base")
    alias(libs.plugins.jetbrains.compose.multiplatform)
    alias(libs.plugins.jetbrains.compose.compiler)
}

kotlin {
    sourceSets {
        commonMain.dependencies {
            implementation(libs.koin.core)
            implementation(libs.koin.compose)
            implementation(libs.koin.compose.viewmodel)
            implementation(libs.androidx.lifecycle.viewmodel)
            implementation(libs.androidx.lifecycle.viewmodelCompose)
            implementation(libs.androidx.lifecycle.runtime.compose)
            implementation(libs.compose.runtime)
        }
    }
}
```

`di/src/commonMain/kotlin/Probe.kt`

```kotlin
package probe.di

import androidx.lifecycle.ViewModel
import androidx.compose.runtime.Composable
import org.koin.compose.viewmodel.koinViewModel
import org.koin.core.module.dsl.viewModelOf
import org.koin.dsl.koinApplication
import org.koin.dsl.module

class ProbeViewModel : ViewModel()
class ProbeService

val probeModule = module {
    single { ProbeService() }
    viewModelOf(::ProbeViewModel)
}

fun resolveRegisteredService(): ProbeService =
    koinApplication { modules(probeModule) }.koin.get()

@Composable
fun diProbe(): ProbeViewModel = koinViewModel()
```

`compose/build.gradle.kts`

```kotlin
plugins {
    id("wasm.probe.base")
    alias(libs.plugins.jetbrains.compose.multiplatform)
    alias(libs.plugins.jetbrains.compose.compiler)
}

kotlin {
    sourceSets {
        commonMain.dependencies {
            implementation(libs.compose.runtime)
            implementation(libs.compose.foundation)
            implementation(libs.compose.material3)
            implementation(libs.compose.ui)
            implementation(libs.compose.components.resources)
        }
    }
}
```

`compose/src/commonMain/kotlin/Probe.kt`

```kotlin
package probe.compose

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import org.jetbrains.compose.resources.painterResource
import meetingsmp_wasm_probes.compose.generated.resources.Res
import meetingsmp_wasm_probes.compose.generated.resources.probe

@Composable
fun composeProbe() {
    Column {
        Text("Wasm probe")
        painterResource(Res.drawable.probe)
    }
}
```

`compose/src/commonMain/composeResources/drawable/probe.xml`

```xml
<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="1dp" android:height="1dp" android:viewportWidth="1" android:viewportHeight="1">
    <path android:fillColor="#FF000000" android:pathData="M0,0h1v1h-1z" />
</vector>
```

## Limitations

- Production target wiring and compilation of the actual SDK/UI modules are
  downstream work. The standalone fixtures intentionally do not claim that
  enabling `wasmJs` in production will succeed without implementing the
  existing `expect`/`actual` contracts.
- No browser, Wasm runtime, CORS, navigation/history, persistence, secure
  storage, endpoint, auth, or rendering scenario was run.
- No production dependency, source set, target, configuration, or contract was
  changed. Product test/build/detekt/golden gates are not applicable to this
  documentation-only commit; their status is not represented as a pass.
