package org.hermesmobile.app.data

import org.json.JSONObject

/** Typed source identity, shared with existing UI aliases; no text/hash/index guessing. */
data class ViewMessageId(val type: String, val literal: String) {
    companion object {
        fun of(row: JSONObject): ViewMessageId? {
            val value = when { row.has("row_id") -> row.opt("row_id"); row.has("id") -> row.opt("id"); else -> row.opt("message_id") }
            return when (value) {
                is String -> value.takeIf { it.isNotEmpty() }?.let { ViewMessageId("string",it) }
                is Int,is Long -> ViewMessageId("integer",value.toString())
                else -> null
            }
        }
    }
}

data class MobileViewOwner(val instanceId: String,val profileId: String,val authorityEpoch: Long) {
    companion object {
        fun read(value: JSONObject): MobileViewOwner? {
            val instance=value.opt("instance_id") as? String ?: return null
            val profile=value.opt("profile_id") as? String ?: return null
            val epoch=value.opt("authority_epoch")
            if(!MobileViewPages.opaque(instance) || !MobileViewPages.opaque(profile) || !MobileViewPages.integer(epoch))return null
            return MobileViewOwner(instance,profile,(epoch as Number).toLong())
        }
    }
}
data class ViewDisplayKey(val session:String,val binding:String,val ownerScope:String,val owner:MobileViewOwner)
data class ViewReadScope(val display:ViewDisplayKey,val bindingGeneration:Long,val selectionGeneration:Long)
data class MobileViewPage(val rows:List<JSONObject>,val revision:String,val hasMore:Boolean,val cursor:String?,val upperBound:String,val execution:JSONObject,
    val remainder:List<JSONObject> = emptyList(), val partial:Boolean = false, val visibleHead:String? = null, val sourceReturned:Int = rows.size)
/** Cursor and unconsumed older prefix are a single in-memory commit, never persisted. */
data class MobileViewWindow(val rows:List<JSONObject>,val revision:String,val hasMore:Boolean,val cursor:String?,val upperBound:String,val execution:JSONObject,
    val remainder:List<JSONObject> = emptyList(), val sourceHasMore:Boolean = hasMore, val partial:Boolean = false, val visibleHead:String? = null,
    val browsingOlder:Boolean = false)
class ViewWindowLimit : IllegalArgumentException("VIEW_WINDOW_LIMIT")
class ViewPageUnavailable(val code:String): IllegalArgumentException(code)
sealed interface ViewReadResult {
    data object Applied:ViewReadResult
    data object Ignored:ViewReadResult
    data class Unavailable(val code:String):ViewReadResult
}

/** ONE real native/bridge DTO, schema_version1. No illustrative flat or legacy fallback. */
object MobileViewPages {
    const val SCHEMA="mobile-view-page-v1"
    const val LIMIT=15
    private const val MAX_SAFE=9007199254740991L
    fun opaque(value:String)=value.isNotEmpty() && value.none{it.code<32 || it.code==127}
    fun integer(value:Any?)=(value is Int || value is Long) && (value as Number).toLong() in 0..MAX_SAFE
    private fun count(value:Any?):Long {require(integer(value));return (value as Number).toLong()}
    fun supported(c:JSONObject)=c.opt("mobile_view_available")==true &&
        c.optJSONObject("mobile_channel_gates")?.opt("history")==true &&
        c.opt("session_authority")==true && MobileViewOwner.read(c)!=null
    fun unavailableCode(value:JSONObject):String=(value.opt("code") as? String)?.takeIf{
        it in setOf("refresh_required","stale_cursor","invalid_revision","native_page_authority_missing",
            "unsupported_schema","unavailable","session_not_found","invalid_cursor","cursor_scope_mismatch")
    } ?: "UNAVAILABLE"

    fun read(value:JSONObject,scope:ViewReadScope,requestedCursor:String?):MobileViewPage {
        require(value.opt("schema_version") is Int && value.getInt("schema_version")==1)
        require(value.opt("available")==true && value.opt("session_id")==scope.display.session)
        require(value.opt("coverage")=="owner-passive-display-window-v1" &&
            value.opt("authoritative_display")==true && value.opt("atomic")==false)
        require(MobileViewOwner.read(requireNotNull(value.optJSONObject("owner")))==scope.display.owner)
        val p=requireNotNull(value.optJSONObject("pagination"))
        val array=requireNotNull(value.optJSONArray("messages"))
        require(count(p.opt("limit"))==LIMIT.toLong())
        require(count(p.opt("returned"))==array.length().toLong() && array.length()<=LIMIT)
        val sourceReturned=count(p.opt("source_returned"));require(sourceReturned<=LIMIT)
        require(p.opt("has_older") is Boolean && p.has("older_cursor"))
        val more=p.getBoolean("has_older");val rawCursor=p.opt("older_cursor")
        require(rawCursor==JSONObject.NULL || rawCursor is String && opaque(rawCursor) && rawCursor.length<=16384)
        val cursor=rawCursor as? String
        require(if(more)cursor!=null && cursor!=requestedCursor && sourceReturned>0 else cursor==null)
        val w=requireNotNull(value.optJSONObject("window"))
        val revision=w.opt("history_generation") as? String ?: error("Missing structural window")
        val upper=w.opt("upper_bound") as? String ?: error("Missing frozen upper bound")
        require(opaque(revision) && opaque(upper) && w.opt("projection_version")=="canonical-display-v1")
        val rawVisibleHead=if(w.has("visible_head")) w.opt("visible_head") else JSONObject.NULL
        require(rawVisibleHead==JSONObject.NULL || rawVisibleHead is String && opaque(rawVisibleHead))
        val visibleHead=rawVisibleHead as? String
        val raw=requireNotNull(value.optJSONObject("raw_state"))
        require(raw.opt("known") is Boolean && raw.has("is_empty"))
        require(if(raw.getBoolean("known"))raw.opt("is_empty") is Boolean else raw.opt("is_empty")==JSONObject.NULL)
        require(raw.opt("is_empty")!=true || array.length()==0 && sourceReturned==0L && !more)
        val execution=requireNotNull(value.optJSONObject("execution"))
        require(execution.opt("state") in setOf("running","idle","unknown") && execution.has("execution_generation") && execution.has("inflight"))
        require(execution.opt("execution_generation")==JSONObject.NULL || integer(execution.opt("execution_generation")))
        val inflight=execution.opt("inflight")
        require(inflight==JSONObject.NULL || inflight is org.json.JSONArray && inflight.length()==0) // producer has not frozen nonempty element schema
        val stream=requireNotNull(value.optJSONObject("stream"))
        require(stream.has("replay_epoch") && stream.has("last_sequence"))
        require(stream.opt("replay_epoch")==JSONObject.NULL || stream.opt("replay_epoch") is String && opaque(stream.getString("replay_epoch")))
        require(stream.opt("last_sequence")==JSONObject.NULL || integer(stream.opt("last_sequence")))
        val rows=array.objects();require(rows.size==array.length())
        val safeFields=setOf("row_id","role","text","content","name","context","args","arguments","args_summary","status","is_error","result_preview","labels","timestamp","created_at","updated_at","display_kind","display_metadata","display_content","display_commentary","tool_calls","tool_call_id","tool_name","tool_args","reasoning","reasoning_content","reasoning_details","codex_reasoning_items","codex_message_items")
        val native=rows.map { row ->
            val id=row.opt("row_id")
            require(id is String && id.isNotEmpty() || (id is Int || id is Long) && (id as Number).toLong() in -MAX_SAFE..MAX_SAFE)
            val role=row.opt("role");require(role in setOf("user","assistant","system","tool"))
            require(if(role=="tool")row.opt("name") is String && row.opt("context") is String else row.opt("text") is String)
            // Structural ID alias for existing TimelineKeys/quote/voice adapters only. Text remains the exact producer text.
            JSONObject().also { target -> row.keys().forEach { key -> if(key in safeFields)target.put(key,row.opt(key)) };target.put("id",id) }
        }
        require(native.map{ViewMessageId.of(it)}.distinct().size==native.size)
        return MobileViewPage(native,revision,more,cursor,upper,JSONObject(execution.toString()),visibleHead=visibleHead,sourceReturned=sourceReturned.toInt())
    }
    fun latest(page:MobileViewPage):MobileViewWindow {
        bounded(page.rows + page.remainder)
        return MobileViewWindow(page.rows,page.revision,page.hasMore || page.remainder.isNotEmpty(),page.cursor,
            page.upperBound,JSONObject(page.execution.toString()),page.remainder,page.hasMore,page.partial,page.visibleHead)
    }
    private fun bounded(rows:Collection<JSONObject>) {
        if (rows.size > 10_000 || rows.sumOf { it.toString().toByteArray(Charsets.UTF_8).size.toLong() } > 8L*1024*1024) {
            throw ViewWindowLimit()
        }
    }
    /** Explicitly move off the head after the user has acknowledged the window limit. */
    fun moveOlder(window:MobileViewWindow,page:MobileViewPage):MobileViewWindow {
        require(window.revision==page.revision && window.upperBound==page.upperBound)
        return latest(page).copy(visibleHead=window.visibleHead, browsingOlder=true)
    }
    fun prepend(window:MobileViewWindow,page:MobileViewPage):MobileViewWindow {
        require(window.revision==page.revision && window.upperBound==page.upperBound)
        val rows=LinkedHashMap<ViewMessageId,JSONObject>()
        page.rows.forEach{rows[requireNotNull(ViewMessageId.of(it))]=it}
        window.rows.forEach{rows[requireNotNull(ViewMessageId.of(it))]=it} // newer/current range owns overlap content
        bounded(rows.values + page.remainder)
        return MobileViewWindow(rows.values.toList(),window.revision,page.hasMore || page.remainder.isNotEmpty(),page.cursor,
            window.upperBound,JSONObject(page.execution.toString()),page.remainder,page.hasMore,page.partial,window.visibleHead,window.browsingOlder)
    }
    fun refresh(window:MobileViewWindow,page:MobileViewPage):MobileViewWindow {
        if(window.rows.isEmpty())return latest(page)
        val oldIds=window.rows.map{requireNotNull(ViewMessageId.of(it))};val nextIds=page.rows.map{requireNotNull(ViewMessageId.of(it))}
        // Exact source-ID suffix/prefix overlap, not text similarity or guessed numeric adjacency.
        val overlap=(minOf(oldIds.size,nextIds.size) downTo 1).firstOrNull{oldIds.takeLast(it)==nextIds.take(it)}
        if(overlap==null)throw ViewPageUnavailable("CONTINUITY_UNPROVEN")
        val rows=LinkedHashMap<ViewMessageId,JSONObject>()
        window.rows.forEach{rows[requireNotNull(ViewMessageId.of(it))]=it}
        page.rows.forEach{rows[requireNotNull(ViewMessageId.of(it))]=it}
        bounded(rows.values + window.remainder + page.remainder)
        // A single fresh producer page may replace the window only when it
        // re-proves EVERY loaded row as the same literal typed-ID prefix.
        // This adopts a complete source window, never relabels an older range.
        if(nextIds.take(oldIds.size)==oldIds)return latest(page)
        // A partial tail refresh MUST preserve earlier pages and their frozen cursor.
        return window.copy(rows=rows.values.toList(),execution=JSONObject(page.execution.toString()),partial=page.partial,visibleHead=page.visibleHead ?: window.visibleHead)
    }
}
