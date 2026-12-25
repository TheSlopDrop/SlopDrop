package com.slopdrop

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract

/** Device name and save folder, remembered between runs. */
class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("slopdrop", Context.MODE_PRIVATE)

    var name: String
        get() = sp.getString("name", null)?.trim()?.takeIf { it.isNotEmpty() } ?: Wire.baseName()
        set(v) { sp.edit().putString("name", v.trim()).apply() }

    /** Identifies this phone to senders. Kept between runs, so turning receiving off and on (or restarting the app)
     *  doesn't list the same phone twice on the sender. */
    val rid: String
        get() = sp.getString("rid", null)?.takeIf { it.length == 8 }
            ?: randomHex(4).also { sp.edit().putString("rid", it).apply() }

    /** "Quick connect": start joining the sender's network while the "accept?" question is still showing, so the
     *  connection is already there when you tap Accept. Nothing is received until you accept. */
    var earlyJoin: Boolean
        get() = sp.getBoolean("early_join", true)
        set(v) { sp.edit().putBoolean("early_join", v).apply() }

    /** Has joining the sender's Wi-Fi Direct group without Android's "Connect?" prompt ever worked on this phone? */
    var directWorked: Boolean
        get() = sp.getBoolean("direct_ok", false)
        set(v) { sp.edit().putBoolean("direct_ok", v).apply() }

    /** Wi-Fi Direct band for the group this phone creates: 0 = automatic, 5 = 5 GHz, 2 = 2.4 GHz. */
    var band: Int
        get() = sp.getInt("band", 0)
        set(v) { sp.edit().putInt("band", v).apply() }

    var tree: String?
        get() = sp.getString("tree", null)
        set(v) {
            val e = sp.edit()
            if (v == null) e.remove("tree") else e.putString("tree", v)
            e.apply()
        }

    fun folderLabel(): String {
        val t = tree ?: return "Downloads/slopDrop"
        val id = try { DocumentsContract.getTreeDocumentId(Uri.parse(t)) } catch (e: Exception) { return "Custom folder" }
        val path = id.substringAfter(':', id)
        return if (id.startsWith("primary:")) "Internal storage/$path" else path.ifEmpty { "Custom folder" }
    }
}
