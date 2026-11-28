package dev.whysoezzy.meetings

import androidx.lifecycle.ViewModelStore
import dev.whysoezzy.meetings.compose.ui.navigation.AuthCheckNavEvent
import dev.whysoezzy.meetings.compose.viewmodel.AuthCheckViewModel
import dev.whysoezzy.meetings.domain.repository.AuthRepository
import dev.whysoezzy.meetings.domain.usecase.IsLoggedInUseCase
import dev.whysoezzy.meetingssdk.models.AuthResponse
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.setMain
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

@OptIn(ExperimentalCoroutinesApi::class)
class AuthCheckViewModelTest {

    @Test
    fun `logged out auth check emits auth route without network calls`() = runAuthCheckTest(false)

    @Test
    fun `logged in auth check emits main route without network calls`() = runAuthCheckTest(true)

    private fun runAuthCheckTest(loggedIn: Boolean) = runTest {
        Dispatchers.setMain(StandardTestDispatcher(testScheduler))
        val repository = NoNetworkAuthRepository(loggedIn)
        val viewModel = AuthCheckViewModel(IsLoggedInUseCase(repository))
        val store = ViewModelStore().apply { put("auth-check", viewModel) }
        try {
            val stateUpdates = mutableListOf<Boolean>()
            val stateCollector = backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) {
                viewModel.uiState.collect { stateUpdates += it.isLoading }
            }
            val events = mutableListOf<AuthCheckNavEvent>()
            val eventCollector = backgroundScope.launch(UnconfinedTestDispatcher(testScheduler)) {
                viewModel.navEvent.collect { events += it }
            }

            assertTrue(viewModel.uiState.value.isLoading)
            viewModel.checkAuth()
            advanceUntilIdle()

            assertEquals(
                listOf(if (loggedIn) AuthCheckNavEvent.NavigateToMain else AuthCheckNavEvent.NavigateToAuth),
                events,
            )
            assertEquals(listOf(true, false), stateUpdates)
            assertEquals(loggedIn, viewModel.uiState.value.isLoggedIn)
            assertFalse(viewModel.uiState.value.isLoading)
            assertEquals(1, repository.isLoggedInCalls)
            assertEquals(0, repository.networkCalls)
            stateCollector.cancel()
            eventCollector.cancel()
        } finally {
            store.clear()
            Dispatchers.resetMain()
        }
    }

    private class NoNetworkAuthRepository(
        private val loggedIn: Boolean,
    ) : AuthRepository {
        var isLoggedInCalls = 0
        var networkCalls = 0

        override suspend fun sendOtp(phone: String): Result<Unit> {
            networkCalls++
            error("Auth startup must not call the network")
        }

        override suspend fun verifyOtp(
            phone: String,
            code: String,
            name: String?,
            surname: String?,
        ): Result<AuthResponse> {
            networkCalls++
            error("Auth startup must not call the network")
        }

        override suspend fun logout(): Result<Unit> {
            networkCalls++
            error("Auth startup must not call the network")
        }

        override fun isLoggedIn(): Boolean {
            isLoggedInCalls++
            return loggedIn
        }

        override fun isLoggedInFlow(): Flow<Boolean> = error("Startup uses the local predicate")
    }
}
