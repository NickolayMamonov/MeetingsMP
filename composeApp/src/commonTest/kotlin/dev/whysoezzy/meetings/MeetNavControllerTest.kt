package dev.whysoezzy.meetings

import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.runtime.snapshots.SnapshotStateObserver
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.SaverScope
import dev.whysoezzy.meetings.compose.ui.navigation.MeetNavController
import dev.whysoezzy.meetings.compose.ui.navigation.MeetRoute
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertSame
import kotlin.test.assertTrue

class MeetNavControllerTest {

    @Test
    fun `route changes invalidate snapshot observers`() {
        val controller = MeetNavController(MeetRoute.Splash)
        val invalidatedScopes = mutableListOf<Any>()
        val observer = SnapshotStateObserver { it() }
        observer.start()
        try {
            observer.observeReads(
                scope = controller,
                onValueChangedForScope = { invalidatedScopes += it },
            ) {
                controller.currentRoute
            }
            controller.navigateAndClear(MeetRoute.PhoneInput)
            Snapshot.sendApplyNotifications()

            assertEquals(1, invalidatedScopes.size)
            assertSame(controller, invalidatedScopes.single())
        } finally {
            observer.stop()
            observer.clear()
        }
    }

    @Test
    fun `navigate replace and pop preserve the existing stack behavior`() {
        val controller = MeetNavController(MeetRoute.Splash)

        controller.navigate(MeetRoute.PhoneInput)
        controller.replace(MeetRoute.MainScreen)
        assertEquals(MeetRoute.MainScreen, controller.currentRoute)
        assertTrue(controller.popBackStack())
        assertEquals(MeetRoute.Splash, controller.currentRoute)
        assertTrue(controller.popBackStack())
        assertEquals(MeetRoute.Splash, controller.currentRoute)
        assertFalse(controller.popBackStack())
    }

    @Test
    fun `navigate and clear removes all previous routes`() {
        val controller = MeetNavController(MeetRoute.Splash)
        controller.navigate(MeetRoute.PhoneInput)
        controller.navigateAndClear(MeetRoute.MainScreen)

        assertEquals(MeetRoute.MainScreen, controller.currentRoute)
        assertFalse(controller.popBackStack())

        controller.navigateAndClear(MeetRoute.PhoneInput)
        assertEquals(MeetRoute.PhoneInput, controller.currentRoute)
        assertFalse(controller.popBackStack())
    }

    @Test
    fun `saver restores current route and back stack`() {
        val controller = MeetNavController(MeetRoute.Splash)
        controller.navigate(MeetRoute.PhoneInput)
        controller.navigate(MeetRoute.CodeVerification("+10000000000"))
        @Suppress("UNCHECKED_CAST")
        val saver = MeetNavController.Saver as Saver<MeetNavController, List<String>>
        val scope = object : SaverScope {
            override fun canBeSaved(value: Any): Boolean = true
        }
        val saved = with(saver) { scope.save(controller) }!!

        val restored = with(saver) { restore(saved) }!!
        assertEquals(MeetRoute.CodeVerification("+10000000000"), restored.currentRoute)
        assertTrue(restored.popBackStack())
        assertEquals(MeetRoute.PhoneInput, restored.currentRoute)
        assertTrue(restored.popBackStack())
        assertEquals(MeetRoute.Splash, restored.currentRoute)
    }
}
