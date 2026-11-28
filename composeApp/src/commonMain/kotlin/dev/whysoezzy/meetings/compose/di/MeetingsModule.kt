package dev.whysoezzy.meetings.compose.di

import org.koin.dsl.module

/**
 * Koin module for Meetings app — defines ViewModel dependencies
 * consumed by the composeApp module.
 */
val meetingsModule = module {
    includes(
        AppModule,
        AuthModule,
        MeetingsDataModule,
        CommunitiesModule,
        ProfileModule,
        AppGlueModule,
        AuthFeatureModule,
        MainFeatureModule,
        CommunityModule,
        ProfileFeatureModule,
    )
}
