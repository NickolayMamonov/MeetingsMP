package dev.whysoezzy.meetings

import androidx.lifecycle.ViewModelStore
import dev.whysoezzy.meetings.compose.di.meetingsModule
import dev.whysoezzy.meetings.compose.viewmodel.AuthCheckViewModel
import dev.whysoezzy.meetings.compose.viewmodel.CodeVerificationViewModel
import dev.whysoezzy.meetings.compose.viewmodel.CommunityDetailsViewModel
import dev.whysoezzy.meetings.compose.viewmodel.CommunitySubscribersViewModel
import dev.whysoezzy.meetings.compose.viewmodel.MainScreenViewModel
import dev.whysoezzy.meetings.compose.viewmodel.MeetingDetailsViewModel
import dev.whysoezzy.meetings.compose.viewmodel.MeetingParticipantsViewModel
import dev.whysoezzy.meetings.compose.viewmodel.NameInputViewModel
import dev.whysoezzy.meetings.compose.viewmodel.PhoneInputViewModel
import dev.whysoezzy.meetings.compose.viewmodel.ProfileDetailsViewModel
import dev.whysoezzy.meetings.compose.viewmodel.ProfileEditViewModel
import dev.whysoezzy.meetings.domain.repository.AuthRepository
import dev.whysoezzy.meetings.domain.repository.CommunitiesRepository
import dev.whysoezzy.meetings.domain.repository.MeetingsRepository
import dev.whysoezzy.meetings.domain.repository.UsersRepository
import dev.whysoezzy.meetings.domain.usecase.GetAllMeetingsUseCase
import dev.whysoezzy.meetings.domain.usecase.GetCommunityByIdUseCase
import dev.whysoezzy.meetings.domain.usecase.GetCommunityMeetingsUseCase
import dev.whysoezzy.meetings.domain.usecase.GetCommunitySubscribersUseCase
import dev.whysoezzy.meetings.domain.usecase.GetCurrentUserUseCase
import dev.whysoezzy.meetings.domain.usecase.GetMainScreenDataUseCase
import dev.whysoezzy.meetings.domain.usecase.GetMeetingByIdUseCase
import dev.whysoezzy.meetings.domain.usecase.GetMeetingParticipantsUseCase
import dev.whysoezzy.meetings.domain.usecase.GetUserByIdUseCase
import dev.whysoezzy.meetings.domain.usecase.GetUserCommunitiesUseCase
import dev.whysoezzy.meetings.domain.usecase.GetUserMeetingsUseCase
import dev.whysoezzy.meetings.domain.usecase.IsLoggedInUseCase
import dev.whysoezzy.meetings.domain.usecase.JoinMeetingUseCase
import dev.whysoezzy.meetings.domain.usecase.LeaveMeetingUseCase
import dev.whysoezzy.meetings.domain.usecase.LogoutUseCase
import dev.whysoezzy.meetings.domain.usecase.SendOtpUseCase
import dev.whysoezzy.meetings.domain.usecase.SubscribeToCommunityUseCase
import dev.whysoezzy.meetings.domain.usecase.UnsubscribeFromCommunityUseCase
import dev.whysoezzy.meetings.domain.usecase.UpdateUserProfileUseCase
import dev.whysoezzy.meetings.domain.usecase.VerifyOtpUseCase
import dev.whysoezzy.meetingssdk.MeetingsClient
import dev.whysoezzy.meetingssdk.auth.InMemoryTokenProvider
import dev.whysoezzy.meetingssdk.auth.TokenProvider
import dev.whysoezzy.meetingssdk.network.CertificatePins
import org.koin.core.annotation.KoinInternalApi
import org.koin.core.Koin
import org.koin.core.error.DefinitionOverrideException
import org.koin.core.module.Module
import org.koin.core.parameter.parametersOf
import org.koin.dsl.koinApplication
import org.koin.dsl.module
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertSame

@OptIn(KoinInternalApi::class)
class StartupGraphTest {

    @Test
    fun `production graph defines and resolves each startup and feature type once`() {
        meetingsModule.assertUniqueDefinitions()
        val app = koinApplication {
            allowOverride(false)
            modules(meetingsModule)
        }
        val store = ViewModelStore()
        try {
            val provider = InMemoryTokenProvider()
            app.koin.declare(
                provider,
                secondaryTypes = listOf(TokenProvider::class),
                allowOverride = true,
            )
            assertSame(provider, app.koin.get<TokenProvider>())
            assertSame(app.koin.get<TokenProvider>(), app.koin.get<TokenProvider>())
            app.koin.assertRepositoriesAndUseCases()
            app.koin.assertViewModelsResolvable(store)
        } finally {
            store.clear()
            app.close()
        }
    }

    @Test
    fun `production graph rejects duplicate auth check registration`() {
        val conflictingModule = module {
            factory { AuthCheckViewModel(get()) }
        }

        assertFailsWith<DefinitionOverrideException> {
            koinApplication {
                allowOverride(false)
                modules(meetingsModule, conflictingModule)
            }.close()
        }
    }

    @OptIn(KoinInternalApi::class)
    private fun Module.assertUniqueDefinitions() {
        val types = flattenedModules()
            .flatMap { it.mappings.values }
            .distinct()
            .map { it.beanDefinition.primaryType }
        val requiredTypes = listOf(
            TokenProvider::class,
            MeetingsClient::class,
            AuthRepository::class,
            IsLoggedInUseCase::class,
            MeetingsRepository::class,
            CommunitiesRepository::class,
            UsersRepository::class,
            GetAllMeetingsUseCase::class,
            GetMainScreenDataUseCase::class,
            GetMeetingByIdUseCase::class,
            GetMeetingParticipantsUseCase::class,
            JoinMeetingUseCase::class,
            LeaveMeetingUseCase::class,
            SendOtpUseCase::class,
            VerifyOtpUseCase::class,
            UpdateUserProfileUseCase::class,
            GetCommunityByIdUseCase::class,
            GetCommunityMeetingsUseCase::class,
            GetCommunitySubscribersUseCase::class,
            SubscribeToCommunityUseCase::class,
            UnsubscribeFromCommunityUseCase::class,
            GetCurrentUserUseCase::class,
            GetUserByIdUseCase::class,
            GetUserMeetingsUseCase::class,
            GetUserCommunitiesUseCase::class,
            LogoutUseCase::class,
            AuthCheckViewModel::class,
            PhoneInputViewModel::class,
            CodeVerificationViewModel::class,
            NameInputViewModel::class,
            MainScreenViewModel::class,
            MeetingDetailsViewModel::class,
            MeetingParticipantsViewModel::class,
            CommunityDetailsViewModel::class,
            CommunitySubscribersViewModel::class,
            ProfileDetailsViewModel::class,
            ProfileEditViewModel::class,
        )
        requiredTypes.forEach { type ->
            assertEquals(1, types.count { it == type }, "Expected exactly one production definition for $type")
        }
        assertEquals(1, types.count { it == dev.whysoezzy.meetingssdk.auth.TokenStorage::class })
        assertEquals(1, types.count { it == CertificatePins::class })
    }

    private fun Koin.assertRepositoriesAndUseCases() {
        assertSame(get<MeetingsClient>(), get<MeetingsClient>())
        assertSame(get<AuthRepository>(), get<AuthRepository>())
        get<CertificatePins>()
        get<AuthRepository>()
        get<MeetingsRepository>()
        get<CommunitiesRepository>()
        get<UsersRepository>()
        get<IsLoggedInUseCase>()
        get<GetAllMeetingsUseCase>()
        get<GetMainScreenDataUseCase>()
        get<GetMeetingByIdUseCase>()
        get<GetMeetingParticipantsUseCase>()
        get<JoinMeetingUseCase>()
        get<LeaveMeetingUseCase>()
        get<SendOtpUseCase>()
        get<VerifyOtpUseCase>()
        get<UpdateUserProfileUseCase>()
        get<GetCommunityByIdUseCase>()
        get<GetCommunityMeetingsUseCase>()
        get<GetCommunitySubscribersUseCase>()
        get<SubscribeToCommunityUseCase>()
        get<UnsubscribeFromCommunityUseCase>()
        get<GetCurrentUserUseCase>()
        get<GetUserByIdUseCase>()
        get<GetUserMeetingsUseCase>()
        get<GetUserCommunitiesUseCase>()
        get<LogoutUseCase>()
    }

    private fun Koin.assertViewModelsResolvable(store: ViewModelStore) {
        listOf(
            get<AuthCheckViewModel>(),
            get<PhoneInputViewModel>(),
            get<CodeVerificationViewModel> { parametersOf("synthetic-phone") },
            get<NameInputViewModel>(),
            get<MainScreenViewModel>(),
            get<MeetingDetailsViewModel>(),
            get<MeetingParticipantsViewModel>(),
            get<CommunityDetailsViewModel>(),
            get<CommunitySubscribersViewModel>(),
            get<ProfileDetailsViewModel>(),
            get<ProfileEditViewModel>(),
        ).forEachIndexed { index, viewModel -> store.put("viewModel-$index", viewModel) }
    }

    @OptIn(KoinInternalApi::class)
    private fun Module.flattenedModules(): List<Module> {
        val result = mutableListOf<Module>()
        fun visit(module: Module) {
            if (result.any { it === module }) return
            result += module
            module.includedModules.forEach(::visit)
        }
        visit(this)
        return result
    }
}
