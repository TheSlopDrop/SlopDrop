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
