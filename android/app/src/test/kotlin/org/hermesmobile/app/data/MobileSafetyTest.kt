package org.hermesmobile.app.data
import org.junit.Test
import org.junit.Assert.*
class MobileSafetyTest {
 @Test fun health200DoesNotProvePcOnline() { assertFalse(MobileSafety.pcOnline(true,false,false)); assertFalse(MobileSafety.pcOnline(true,true,false)); assertTrue(MobileSafety.pcOnline(true,true,true)) }
 @Test fun decisionsFailClosed() { assertFalse(MobileSafety.mobileDecision("sudo",listOf("once"),"once")); assertFalse(MobileSafety.mobileDecision("approval",emptyList(),"once")); assertTrue(MobileSafety.mobileDecision("approval",listOf("deny"),"deny")) }
 @Test fun opaqueReferencesOnly() { assertFalse(MobileSafety.validRequestRef("session/prompt")); assertTrue(MobileSafety.validRequestRef("a".repeat(64))) }
 @Test fun acceptedDoesNotConsumeUnsettledLimit() { assertFalse(MobileSafety.unsettled("accepted")); assertTrue(MobileSafety.unsettled("unknown")) }
}
