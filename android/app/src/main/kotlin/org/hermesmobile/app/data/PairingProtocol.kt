package org.hermesmobile.app.data
import org.json.JSONObject

/** No credential is exposed before status, identity and the complete bundle are checked. */
class PairingProtocol {
 fun start(response: JSONObject): String {
  val id = response.optString("pairing_id")
  require(id.matches(Regex("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")) && response.optString("status") == "pending")
  require(!response.has("access_token") && !response.has("refresh_token"))
  return id
 }
 fun accept(id: String, response: JSONObject, save: (JSONObject) -> Unit): String {
  require(response.optString("pairing_id") == id) { "Niezgodna odpowiedź parowania" }
  val status = response.optString("status")
  require(status in setOf("pending", "approved", "expired", "denied", "revoked"))
  if (status != "approved") {
   require(!response.has("access_token") && !response.has("refresh_token"))
   return status
  }
  require(response.opt("access_token") is String && response.opt("refresh_token") is String && response.optString("access_token").isNotBlank() && response.optString("refresh_token").isNotBlank() && response.optString("token_type") == "Bearer" && response.optInt("expires_in") > 0) { "Niepełne poświadczenia — utwórz nowe zaproszenie na PC" }
  save(JSONObject(response.toString()))
  return status
 }
}
