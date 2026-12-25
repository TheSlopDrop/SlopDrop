package com.slopdrop

import android.provider.DocumentsContract
import android.Manifest
import android.app.Activity
import android.app.Dialog
import android.bluetooth.BluetoothManager
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.ColorDrawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.location.LocationManager
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputFilter
import android.text.TextUtils
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.view.WindowManager
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast

class MainActivity : Activity() {
    private val ui = Handler(Looper.getMainLooper())
    private lateinit var pal: Pal
    private lateinit var prefs: Prefs
    private lateinit var body: FrameLayout
    private lateinit var tabs: LinearLayout
    private val tabViews = ArrayList<Pair<TextView, TextView>>()
    private var tab = 0
    private var inTransfer = false
    private var transferDone = false

    private var items = listOf<Item>()
    private var sendTo: Wire.Msg? = null        // a device tapped before any file was chosen
    private var radio: BleRadio? = null
    private var sender: Sender? = null
    private var receiver: Receiver? = null
    private var askDialog: Dialog? = null
    private var pending: (() -> Unit)? = null
    private var pendingFail: (() -> Unit)? = null

    // send tab
    private var scanning = false
    private var scanErr: String? = null
    private val peers = LinkedHashMap<String, Pair<Wire.Msg, Long>>()
    private var peersKey = ""
    private var nearbyBox: LinearLayout? = null

    // the Wi-Fi Direct group is created in the background while the Send tab is open (see Hotspot)
    private var hotspot: Hotspot? = null
    private var keepWarm = false

    // transfer screen (sending)
    private var txRing: RingView? = null
    private var txStatus: TextView? = null
    private var txDetail: TextView? = null
    private var txBtn: TextView? = null

    // receive tab
    private var receiverOn = false
    private var recvBusy = false
    private var recvStatus = ""
    private var recvError = false
    private var recvProgress = 0f
    private var recvDetail = ""
    private var recvRadar: RadarView? = null
    private var recvRing: RingView? = null
    private var recvStatusView: TextView? = null
    private var recvNameView: TextView? = null
    private var recvHeadView: TextView? = null
    private var recvCancelBtn: TextView? = null

    // swipe left/right between the Send and Receive tabs
    private var swipeX = 0f
    private var swipeY = 0f
    private var swipeT = 0L
    private var swipeOn = false

    private val MATCH = ViewGroup.LayoutParams.MATCH_PARENT
    private val WRAP = ViewGroup.LayoutParams.WRAP_CONTENT

    // ------------------------------------------------------------------ view helpers
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun lp(w: Int = MATCH, h: Int = WRAP, top: Int = 0, bottom: Int = 0) =
        LinearLayout.LayoutParams(w, h).apply { topMargin = dp(top); bottomMargin = dp(bottom) }

    private fun column() = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }

    private fun label(t: String, sp: Float, color: Int, bold: Boolean = false, center: Boolean = false) =
        TextView(this).apply {
            text = t; textSize = sp; setTextColor(color)
            if (bold) typeface = Typeface.DEFAULT_BOLD
            if (center) gravity = Gravity.CENTER
        }

    private fun button(t: String, primary: Boolean, onClick: () -> Unit) = TextView(this).apply {
        text = t; textSize = 16f; typeface = Typeface.DEFAULT_BOLD; gravity = Gravity.CENTER
        setTextColor(if (primary) Color.WHITE else pal.accent)
        val base = round(if (primary) pal.accent else pal.accentSoft, dp(14).toFloat())
        background = RippleDrawable(ColorStateList.valueOf(0x33000000), base, null)
        isClickable = true
        setOnClickListener { onClick() }
        layoutParams = lp(h = dp(52), top = 10)
    }

    private fun card(vararg v: View) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        background = round(pal.card, dp(18).toFloat())
        setPadding(dp(18), dp(18), dp(18), dp(18))
        v.forEach { addView(it) }
        layoutParams = lp(bottom = 12)
    }

    private fun circleIcon(glyph: String, size: Int, bg: Int, fg: Int, sp: Float) = TextView(this).apply {
        text = glyph; textSize = sp; setTextColor(fg); typeface = Typeface.DEFAULT_BOLD; gravity = Gravity.CENTER
        background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(bg) }
        layoutParams = LinearLayout.LayoutParams(dp(size), dp(size)).apply { gravity = Gravity.CENTER_HORIZONTAL }
    }

    /** [footer] stays pinned under the scrolling part, so it can't be missed. */
    private fun screen(content: LinearLayout, footer: View? = null) {
        body.removeAllViews()
        content.setPadding(dp(20), dp(24), dp(20), dp(20))
        val scroll = ScrollView(this).apply {
            isFillViewport = true
            // there's more below: keep the scroll bar on screen and fade out the edge
            isVerticalScrollBarEnabled = true
            isScrollbarFadingEnabled = false
            isVerticalFadingEdgeEnabled = true
            setFadingEdgeLength(dp(48))
            addView(content, FrameLayout.LayoutParams(MATCH, WRAP))
        }
        if (footer == null) body.addView(scroll) else body.addView(column().apply {
            layoutParams = FrameLayout.LayoutParams(MATCH, MATCH)
            addView(scroll, LinearLayout.LayoutParams(MATCH, 0, 1f))
            addView(footer)
        })
    }

    private fun toast(t: String) = Toast.makeText(this, t, Toast.LENGTH_LONG).show()

    private fun heading(col: LinearLayout, title: String, sub: String) {
        col.addView(label(title, 34f, pal.text, true))
        col.addView(label(sub, 15f, pal.sub).apply { setPadding(0, dp(2), 0, dp(20)) })
    }

    // ------------------------------------------------------------------ lifecycle
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Drag and drop of files from another app (split screen)
        window.decorView.setOnDragListener { _, e ->
            if (e.action == android.view.DragEvent.ACTION_DROP) {
                requestDragAndDropPermissions(e)
                val clip = e.clipData
                load((0 until clip.itemCount).mapNotNull { clip.getItemAt(it).uri })
            }
            true
        }
        val dark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        pal = Pal(dark)
        prefs = Prefs(this)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.statusBarColor = pal.bg
        window.navigationBarColor = pal.card
        if (!dark) {
            window.decorView.systemUiVisibility =
                View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
        }
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setBackgroundColor(pal.bg) }
        body = FrameLayout(this)
        root.addView(body, LinearLayout.LayoutParams(MATCH, 0, 1f))
        root.addView(View(this).apply { setBackgroundColor(pal.line) }, LinearLayout.LayoutParams(MATCH, 1))
        tabs = buildTabs()
        root.addView(tabs)
        setContentView(root)
        showTab(0)
        if (!hasPerms()) withPermissions { if (tab == 0) showTab(0) } else ensureWarm()
        if (savedInstanceState == null) takeShared(intent)
    }

    override fun onResume() {
        super.onResume()
        keepWarm = false
        if (tab == 0 && !inTransfer) { refreshScan(); ensureWarm() }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        // Bluetooth or Wi-Fi switched on from the quick settings: carry on without being asked
        if (hasFocus && scanErr != null) { scanErr = null; refreshScan(); ensureWarm() }
    }

    override fun onStop() {
        if (!keepWarm) { coolHotspot(); stopScan() }   // no scanning in the background; a file picker doesn't count
        super.onStop()
    }

    private fun ensureWarm() {
        if (hotspot != null || inTransfer || receiverOn || !hasPerms() || checkRadios() != null) return
        try {
            hotspot = Hotspot(this, prefs.band).also { it.warm() }
        } catch (e: Exception) {
            hotspot = null
        }
    }

    private fun coolHotspot() {
        hotspot?.cool()
        hotspot = null
    }

    override fun onDestroy() {
        coolHotspot()
        stopScan()
        sender?.cancel()
        receiver?.stop()
        super.onDestroy()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (inTransfer) {
            if (transferDone) finishTransfer() else sender?.cancel()
        } else super.onBackPressed()
    }

    // ------------------------------------------------------------------ swipe between tabs
    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (!inTransfer) {
            when (ev.actionMasked) {
                MotionEvent.ACTION_DOWN -> { swipeX = ev.x; swipeY = ev.y; swipeT = ev.eventTime; swipeOn = true }
                MotionEvent.ACTION_POINTER_DOWN, MotionEvent.ACTION_CANCEL -> swipeOn = false
                MotionEvent.ACTION_UP -> if (swipeOn) {
                    swipeOn = false
                    val dx = ev.x - swipeX
                    val dy = ev.y - swipeY
                    val fast = ev.eventTime - swipeT < 800
                    // a clear sideways swipe: far enough, and mostly horizontal (so scrolling up/down doesn't trigger it)
                    if (fast && Math.abs(dx) > dp(70) && Math.abs(dx) > Math.abs(dy) * 1.5f) {
                        val target = if (dx < 0) 1 else 0       // swipe left -> Receive, swipe right -> Send
                        if (target != tab) swipeTo(target, dx < 0)
                    }
                }
            }
        }
        return super.dispatchTouchEvent(ev)
    }

    private fun swipeTo(i: Int, fromRight: Boolean) {
        showTab(i)
        body.translationX = (if (fromRight) 1 else -1) * dp(48).toFloat()
        body.alpha = 0.2f
        body.animate().translationX(0f).alpha(1f).setDuration(180).start()
    }

    // ------------------------------------------------------------------ tabs
    private fun buildTabs(): LinearLayout {
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(pal.card)
            setPadding(0, dp(8), 0, dp(8))
        }
        listOf("↑" to "Send", "↓" to "Receive").forEachIndexed { i, (glyph, name) ->
            val item = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER
                isClickable = true
                setOnClickListener { if (!inTransfer) showTab(i) }
                layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
            }
            val g = label(glyph, 22f, pal.sub, true, true)
            val n = label(name, 11f, pal.sub, true, true)
            item.addView(g); item.addView(n)
            bar.addView(item)
            tabViews.add(g to n)
        }
        return bar
    }

    private fun refreshTabs() {
        tabViews.forEachIndexed { i, (g, n) ->
            val c = if (i == tab) pal.accent else pal.sub
            g.setTextColor(c); n.setTextColor(c)
        }
    }

    private fun showTab(i: Int) {
        val switched = i != tab
        tab = i
        refreshTabs()
        if (switched) sendTo = null
        if (i != 0) { stopScan(); coolHotspot() }
        // visible to others while the Receive screen is up; a transfer in progress is never cut off
        if (i == 0 && switched && receiverOn && receiver?.isBusy != true) stopReceive()
        if (i == 0) sendScreen() else receiveScreen()
        if (i == 1 && switched && !receiverOn) toggleReceive(true)
    }

    // ------------------------------------------------------------------ SEND tab
    private var scanBar: View? = null

    private fun sendScreen() {
        val col = column()
        heading(col, "Send", "Tap a device and pick files, or pick files first.")
        col.addView(nameChip())
        col.addView(bandChip())
        if (items.isEmpty()) {
            val buttons = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; layoutParams = lp(top = 14) }
            buttons.addView(button("Choose files", true) { pickFiles() }
                .apply { layoutParams = LinearLayout.LayoutParams(0, dp(52), 1f).apply { rightMargin = dp(5) } })
            buttons.addView(button("Choose folder", false) { pickDir() }
                .apply { layoutParams = LinearLayout.LayoutParams(0, dp(52), 1f).apply { leftMargin = dp(5) } })
            col.addView(card(
                label("No files selected", 18f, pal.text, true, true),
                label("Photos, videos, documents – anything.", 14f, pal.sub, false, true).apply { setPadding(0, dp(4), 0, 0) },
                buttons,
            ))
        } else {
            val total = items.sumOf { it.size }
            val rows = ArrayList<View>()
            rows += label("${items.size} file${if (items.size != 1) "s" else ""}", 20f, pal.text, true)
            rows += label(human(total), 14f, pal.sub)
            items.groupBy { it.name.substringBefore('/') }.forEach { (top, group) ->
                val folder = group[0].name.contains('/')
                val info = if (folder) "📁 $top (${group.size} files, ${human(group.sumOf { it.size })})" else "$top (${human(group[0].size)})"
                rows += label("✕   $info", 14f, pal.text).apply {
                    maxLines = 1; ellipsize = TextUtils.TruncateAt.MIDDLE; setPadding(0, dp(12), 0, dp(4))
                    contentDescription = "Remove $top"
                    setOnClickListener { items = items.filter { i -> i.name.substringBefore('/') != top }; showTab(0) }
                }
            }
            rows += button("Add files", false) { pickFiles() }.apply { layoutParams = lp(h = dp(48), top = 14) }
            rows += button("Add folder", false) { pickDir() }.apply { layoutParams = lp(h = dp(48), top = 8) }
            rows += button("Clear all", false) { items = emptyList(); showTab(0) }.apply { layoutParams = lp(h = dp(48), top = 8) }
            col.addView(card(*rows.toTypedArray()))
        }
        col.addView(label("NEARBY DEVICES", 12f, pal.sub, true).apply {
            letterSpacing = 0.08f; setPadding(dp(4), dp(10), 0, dp(10))
        })
        val box = column()
        nearbyBox = box
        col.addView(box)
        val scan = button("Scan for devices", true) { withPermissions { startScan() } }
        val bar = column().apply { setPadding(dp(20), 0, dp(20), dp(12)); addView(scan) }
        scanBar = bar                                   // renderNearby shows it only when there's something to scan for
        screen(col, bar)
        refreshScan()
        ensureWarm()
    }

    /** Look for devices whenever the Send screen is up, with or without files, so they're listed when you need them. */
    private fun refreshScan() {
        if (tab != 0 || inTransfer) return
        val allowed = hasPerms()
        val err = if (allowed) checkRadios() else null
        if (err != null) { stopScan(); scanErr = err; renderNearby() }
        else if (allowed && !scanning) startScan()
        else renderNearby()
    }

    private fun scanHint(): String = scanErr
        ?: if (scanning) "Looking for devices…\nOn the other device, open slopDrop and go to Receive."
        else "Tap Scan to look for nearby devices."

    private fun renderNearby() {
        val box = nearbyBox ?: return
        box.removeAllViews()
        scanBar?.visibility = if (peers.isEmpty() && !scanning) View.VISIBLE else View.GONE
        if (peers.isEmpty()) {
            box.addView(RadarView(this, pal).apply {
                active = scanning
                layoutParams = LinearLayout.LayoutParams(dp(200), dp(200)).apply {
                    gravity = Gravity.CENTER_HORIZONTAL; topMargin = dp(4)
                }
            })
            box.addView(label(scanHint(), 14f, pal.sub, false, true).apply { setPadding(dp(12), dp(6), dp(12), dp(10)) })
        } else {
            peers.values.forEach { (m, _) -> box.addView(deviceRow(m)) }
            if (scanning) box.addView(label("Searching…", 13f, pal.sub, false, true).apply { setPadding(0, dp(4), 0, dp(4)) })
        }
    }

    private fun deviceRow(m: Wire.Msg): View {
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = RippleDrawable(ColorStateList.valueOf(0x22000000), round(pal.card, dp(18).toFloat()), null)
            setPadding(dp(14), dp(12), dp(14), dp(12))
            layoutParams = lp(bottom = 10)
            isClickable = true
            setOnClickListener { tapDevice(m) }
        }
        val initial = m.name.firstOrNull { it.isLetterOrDigit() }?.uppercase() ?: "?"
        val av = circleIcon(initial, 44, pal.accent, Color.WHITE, 18f).apply {
            layoutParams = LinearLayout.LayoutParams(dp(44), dp(44))
        }
        val tx = column().apply {
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f).apply { leftMargin = dp(14) }
            addView(label(m.name, 17f, pal.text, true))
            addView(label(when (m.plat) { Wire.PC -> "Computer"; Wire.MAC -> "Mac"; else -> "Phone" }, 13f, pal.sub))
        }
        row.addView(av); row.addView(tx); row.addView(label("›", 26f, pal.sub))
        return row
    }

    private fun startScan() {
        radio?.stop()
        scanErr = null
        val now = System.currentTimeMillis()
        peers.entries.removeAll { now - it.value.second > 8000 }; peersKey = ""
        val r = BleRadio(this)
        radio = r
        scanning = true
        r.scan({ m ->
            if (m.type == Wire.RECEIVER) {
                peers[m.rid] = m to System.currentTimeMillis()
                renderNearbyIfChanged()
            }
        }, { why -> scanErr = why; scanning = false; renderNearby() })
        ui.removeCallbacks(pruneTask)
        ui.postDelayed(pruneTask, 2000)
        renderNearby()
    }

    private fun stopScan() {
        scanning = false
        ui.removeCallbacks(pruneTask)
        radio?.stop(); radio = null
    }

    private val pruneTask = object : Runnable {
        override fun run() {
            if (!scanning || tab != 0 || inTransfer) return
            val now = System.currentTimeMillis()
            peers.entries.removeAll { now - it.value.second > 8000 }
            renderNearbyIfChanged()
            ui.postDelayed(this, 2000)
        }
    }

    /**
     * One device can appear under two ids (an older app version picks a new id on every start): drop the entry that has
     * gone quiet when another one with the same name and type was heard after it. Two real devices that share a name
     * both keep broadcasting, so both stay.
     */
    private fun dropSuperseded() {
        val now = System.currentTimeMillis()
        val gone = peers.entries.filter { (rid, v) ->
            now - v.second > 2500 && peers.any { (other, w) ->
                other != rid && w.first.name == v.first.name && w.first.plat == v.first.plat && w.second > v.second
            }
        }.map { it.key }
        gone.forEach { peers.remove(it) }
    }

    private fun renderNearbyIfChanged() {
        dropSuperseded()
        val key = peers.keys.sorted().joinToString(",")
        if (key == peersKey) return
        peersKey = key
        renderNearby()
    }

    private fun pickDir() {
        sendTo = null
        keepWarm = true
        startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE), 4)
    }

    private fun walk(tree: Uri, id: String, path: String, out: MutableList<Item>) {
        val kids = DocumentsContract.buildChildDocumentsUriUsingTree(tree, id)
        val cols = arrayOf(DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME,
            DocumentsContract.Document.COLUMN_MIME_TYPE, DocumentsContract.Document.COLUMN_SIZE)
        contentResolver.query(kids, cols, null, null, null)?.use { c ->
            while (c.moveToNext()) {
                val child = c.getString(0)
                val name = c.getString(1) ?: continue
                if (name.startsWith(".")) continue
                if (c.getString(2) == DocumentsContract.Document.MIME_TYPE_DIR) walk(tree, child, "$path/$name", out)
                else if (!c.isNull(3)) out.add(Item(DocumentsContract.buildDocumentUriUsingTree(tree, child), "$path/$name", c.getLong(3)))
            }
        }
    }

    private fun addFolder(tree: Uri) = Thread {
        val out = ArrayList<Item>()
        try {
            val id = DocumentsContract.getTreeDocumentId(tree)
            val root = loadName(DocumentsContract.buildDocumentUriUsingTree(tree, id))
            walk(tree, id, root, out)
        } catch (_: Exception) { out.clear() }
        runOnUiThread { sendTo = null; addItems(out) }
    }.start()

    private fun loadName(uri: Uri): String =
        contentResolver.query(uri, arrayOf(DocumentsContract.Document.COLUMN_DISPLAY_NAME), null, null, null)
            ?.use { if (it.moveToFirst()) it.getString(0) else null } ?: "folder"

    private fun addItems(found: List<Item>) {
        if (isDestroyed) return
        val target = sendTo
        sendTo = null
        if (found.isEmpty()) { toast("Couldn't find any files to add."); return }
        val used = items.mapTo(HashSet()) { it.name }
        val list = ArrayList(items)
        for (it in found) {
            val dot = it.name.lastIndexOf('.').takeIf { d -> d > it.name.lastIndexOf('/') + 1 } ?: it.name.length
            var name = it.name
            var n = 1
            while (!used.add(name)) name = it.name.substring(0, dot) + " (${n++})" + it.name.substring(dot)
            list.add(Item(it.uri, name, it.size))
        }
        items = list
        if (inTransfer) return          // arrived late (a big folder, drag and drop): kept for the next transfer
        if (target != null && tab == 0) { choose(peers[target.rid]?.first ?: target); return }
        showTab(0)
        if (!hasPerms()) withPermissions { showTab(0) }
    }

    private fun pickFiles() {
        sendTo = null
        val i = Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }
        keepWarm = true
        startActivityForResult(i, 1)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 3) {
            val uri = data?.data
            if (resultCode == RESULT_OK && uri != null) {
                try {
                    contentResolver.takePersistableUriPermission(
                        uri, Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION)
                } catch (e: Exception) {
                    toast("Couldn't keep access to that folder. Please choose a different one.")
                    return
                }
                prefs.tree = uri.toString()
                if (tab == 1) receiveScreen()
            }
            return
        }
        if (requestCode == 4) {
            if (resultCode == RESULT_OK) data?.data?.let { addFolder(it) }
            return
        }
        if (requestCode != 1) return
        if (resultCode != RESULT_OK || data == null) { sendTo = null; return }
        val uris = ArrayList<Uri>()
        data.clipData?.let { c -> for (i in 0 until c.itemCount) uris.add(c.getItemAt(i).uri) }
        if (uris.isEmpty()) data.data?.let { uris.add(it) }
        load(uris)
    }

    private fun load(uris: List<Uri>) = Thread {
        val found = uris.mapNotNull { loadItem(this, it) }
        runOnUiThread { addItems(found) }
    }.start()

    /** "Share → slopDrop" from another app: the files are chosen already, only the device is left to tap. */
    @Suppress("DEPRECATION")
    private fun takeShared(intent: Intent?) {
        val uris: List<Uri> = when (intent?.action) {
            Intent.ACTION_SEND -> listOfNotNull(intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM))
            Intent.ACTION_SEND_MULTIPLE -> intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM) ?: emptyList()
            else -> return
        }.filter { it.scheme == "content" }    // never file:, which another app could aim at our own private files
        if (uris.isEmpty()) { toast("slopDrop can send files and photos, but not plain text."); return }
        sendTo = null
        items = emptyList()
        if (inTransfer) { if (transferDone) finishTransfer() } else if (tab != 0) showTab(0)
        load(uris)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        takeShared(intent)
    }

    private fun tapDevice(peer: Wire.Msg) {
        if (items.isNotEmpty()) { choose(peer); return }
        pickFiles()
        sendTo = peer               // send as soon as the picker comes back
    }

    private fun choose(peer: Wire.Msg) {
        if (receiver?.isBusy == true) { toast("Files are still arriving. Wait for them, or cancel on the Receive screen."); return }
        if (items.size > 9999) { toast("That's ${items.size} files; at most 9999 can go at once. Zip the folder first."); return }
        checkRadios()?.let { toast(it); showTab(0); return }
        val warm = hotspot?.takeIf { it.state != 3 }
        if (warm == null) coolHotspot()         // one that failed to start still holds its port
        val hot = warm ?: try {
            Hotspot(this, prefs.band).also { it.warm() }
        } catch (e: ShareError) { toast(e.message ?: "Couldn't prepare the Wi-Fi network."); return }
        hotspot = null
        stopScan()
        if (receiverOn) stopReceive()
        transferScreen("Sending to ${peer.name}")
        val s = Sender(this, items, prefs.name, peer, sendCb, hot)
        sender = s
        s.start()
    }

    // ------------------------------------------------------------------ transfer screen (sending)
    private fun transferScreen(title: String) {
        inTransfer = true
        transferDone = false
        tabs.visibility = View.GONE
        val col = column().apply { gravity = Gravity.CENTER_HORIZONTAL }
        col.addView(label(title, 22f, pal.text, true, true).apply { setPadding(0, dp(36), 0, dp(4)) })
        col.addView(label("Keep both devices close together", 14f, pal.sub, false, true))
        val ring = RingView(this, pal).apply {
            big = "0%"
            layoutParams = LinearLayout.LayoutParams(dp(230), dp(230)).apply {
                topMargin = dp(32); bottomMargin = dp(28); gravity = Gravity.CENTER_HORIZONTAL
            }
        }
        txRing = ring
        col.addView(ring)
        txStatus = label("Starting…", 16f, pal.text, false, true).also { col.addView(it) }
        txDetail = label("", 13f, pal.sub, false, true).apply { setPadding(0, dp(4), 0, 0) }.also { col.addView(it) }
        val btn = button("Cancel", false) { sender?.cancel() }.apply { layoutParams = lp(h = dp(52), top = 36) }
        txBtn = btn
        col.addView(btn)
        screen(col)
    }

    private fun finishTransfer() {
        sender = null
        inTransfer = false
        transferDone = false
        tabs.visibility = View.VISIBLE
        showTab(0)
    }

    private val sendCb = object : Callbacks {
        override fun status(t: String) {
            ui.post {
                txStatus?.text = t
                txStatus?.setTextColor(if (t.startsWith("Failed")) pal.red else pal.text)
            }
        }

        override fun progress(done: Long, total: Long, speed: Double) {
            ui.post {
                val f = done.toFloat() / maxOf(total, 1L).toFloat()
                txRing?.progress = f
                txRing?.big = "${(f * 100).toInt()}%"
                txRing?.small = "${human(speed)}/s"
                txStatus?.text = "Sending…"
                txDetail?.text = "${human(done)} of ${human(total)}"
            }
        }

        override fun done(ok: Boolean, msg: String) {
            ui.post {
                txStatus?.text = msg
                txStatus?.setTextColor(if (ok) pal.green else if (msg.startsWith("Cancelled")) pal.text else pal.red)
                if (ok) txRing?.state = 1 else if (!msg.startsWith("Cancelled")) txRing?.state = 2
                txDetail?.text = ""
                transferDone = true
                txBtn?.text = "Done"
                txBtn?.setOnClickListener { finishTransfer() }
            }
        }
    }

    // ------------------------------------------------------------------ RECEIVE tab
    private fun receiveScreen() {
        val col = column()
        heading(col, "Receive", "Tap the icon to start or stop receiving.")
        col.addView(nameChip())
        col.addView(quickChip())
        recvHeadView = label("", 22f, pal.text, true, true).apply { setPadding(0, dp(4), 0, dp(2)) }
        col.addView(recvHeadView)
        val stage = FrameLayout(this)
        recvRadar = RadarView(this, pal).apply {
            on = receiverOn
            active = receiverOn
            isClickable = true
            setOnClickListener { if (!recvBusy) toggleReceive(!receiverOn) }
        }
        recvRing = RingView(this, pal).apply { visibility = View.GONE }
        stage.addView(recvRadar, FrameLayout.LayoutParams(dp(250), dp(250), Gravity.CENTER))
        stage.addView(recvRing, FrameLayout.LayoutParams(dp(220), dp(220), Gravity.CENTER))
        col.addView(stage, lp(h = dp(270)))
        recvNameView = label("", 15f, pal.sub, false, true).apply { setPadding(0, dp(6), 0, dp(14)) }
        col.addView(recvNameView)

        val change = label("Change", 15f, pal.accent, true).apply {
            setPadding(dp(14), dp(8), 0, dp(8))
            isClickable = true
            setOnClickListener { pickFolder() }
        }
        val left = column().apply {
            layoutParams = LinearLayout.LayoutParams(0, WRAP, 1f)
            addView(label("SAVED TO", 12f, pal.sub, true).apply { letterSpacing = 0.08f })
            addView(label(prefs.folderLabel(), 16f, pal.text).apply { setPadding(0, dp(4), 0, 0) })
        }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            addView(left)
            addView(change)
        }
        val folderViews = ArrayList<View>()
        folderViews += row
        if (prefs.tree != null) {
            folderViews += label("Reset to Downloads/slopDrop", 13f, pal.accent).apply {
                setPadding(0, dp(8), 0, 0)
                isClickable = true
                setOnClickListener { prefs.tree = null; receiveScreen() }
            }
        }
        col.addView(card(*folderViews.toTypedArray()))
        recvStatusView = label("", 14f, pal.sub, false, true).apply { setPadding(dp(8), dp(4), dp(8), dp(4)) }
        col.addView(recvStatusView)
        recvCancelBtn = button("Cancel", false) {
            recvStatus = "Cancelling…"
            applyRecvState()
            receiver?.cancelSession()          // the sender is told it was cancelled here
        }.apply { visibility = View.GONE }
        col.addView(recvCancelBtn)
        screen(col)
        applyRecvState()
    }

    private fun applyRecvState() {
        recvRadar?.visibility = if (recvBusy) View.GONE else View.VISIBLE
        recvRing?.visibility = if (recvBusy) View.VISIBLE else View.GONE
        recvRadar?.on = receiverOn
        recvRadar?.active = receiverOn
        recvRing?.progress = recvProgress
        recvRing?.big = "${(recvProgress * 100).toInt()}%"
        recvRing?.small = recvDetail
        recvHeadView?.text = if (recvBusy) "Receiving…" else if (receiverOn) "Receiving on" else "Receiving off"
        recvHeadView?.setTextColor(if (receiverOn) pal.accent else pal.sub)
        recvNameView?.text = if (receiverOn) "Visible as “${prefs.name}”" else "Tap the icon to let nearby devices find you"
        recvStatusView?.text = recvStatus
        recvStatusView?.setTextColor(if (recvError) pal.red else pal.sub)
        recvCancelBtn?.visibility = if (recvBusy) View.VISIBLE else View.GONE
    }

    private fun pickFolder() {
        val i = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).apply {
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION or
                Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION or Intent.FLAG_GRANT_PREFIX_URI_PERMISSION)
        }
        keepWarm = true
        startActivityForResult(i, 3)
    }

    // ------------------------------------------------------------------ device name
    private fun nameChip() = TextView(this).apply {
        text = "✎   ${prefs.name}"
        textSize = 15f
        setTextColor(pal.accent)
        typeface = Typeface.DEFAULT_BOLD
        background = round(pal.accentSoft, dp(30).toFloat())
        setPadding(dp(16), dp(9), dp(16), dp(9))
        isClickable = true
        setOnClickListener { askName() }
        layoutParams = lp(w = WRAP, bottom = 16)
    }

    /** Tap to turn "quick connect" on or off: join the sender's network while the question is showing. */
    private fun quickChip() = TextView(this).apply {
        text = "Quick connect:  " + if (prefs.earlyJoin) "On" else "Off"
        textSize = 14f
        setTextColor(pal.sub)
        typeface = Typeface.DEFAULT_BOLD
        background = round(pal.track, dp(30).toFloat())
        setPadding(dp(16), dp(8), dp(16), dp(8))
        isClickable = true
        setOnClickListener {
            prefs.earlyJoin = !prefs.earlyJoin
            text = "Quick connect:  " + if (prefs.earlyJoin) "On" else "Off"
        }
        layoutParams = lp(w = WRAP, bottom = 16)
    }

    /** Tap to cycle the Wi-Fi band this phone uses for transfers: Auto -> 5 GHz -> 2.4 GHz. */
    private fun bandChip() = TextView(this).apply {
        text = "Wi-Fi band:  " + when (prefs.band) { 5 -> "5 GHz"; 2 -> "2.4 GHz"; else -> "Auto (5 GHz first)" }
        textSize = 14f
        setTextColor(pal.sub)
        typeface = Typeface.DEFAULT_BOLD
        background = round(pal.track, dp(30).toFloat())
        setPadding(dp(16), dp(8), dp(16), dp(8))
        isClickable = true
        setOnClickListener {
            prefs.band = when (prefs.band) { 0 -> 5; 5 -> 2; else -> 0 }
            coolHotspot()
            showTab(0)           // rebuilds the screen, which starts a new group on the chosen band
        }
        layoutParams = lp(w = WRAP, bottom = 16)
    }

    private fun askName() {
        val d = Dialog(this)
        d.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val c = column().apply {
            background = round(pal.card, dp(24).toFloat())
            setPadding(dp(22), dp(24), dp(22), dp(18))
        }
        c.addView(label("Device name", 20f, pal.text, true, true))
        c.addView(label("This is what other devices see (up to 16 characters).", 14f, pal.sub, false, true)
            .apply { setPadding(0, dp(6), 0, dp(16)) })
        val input = EditText(this).apply {
            setText(prefs.name)
            setSelectAllOnFocus(true)
            setSingleLine()
            filters = arrayOf(InputFilter.LengthFilter(16))
            setTextColor(pal.text)
            setHintTextColor(pal.sub)
            hint = Wire.baseName()
            textSize = 17f
            background = round(pal.track, dp(12).toFloat())
            setPadding(dp(14), dp(12), dp(14), dp(12))
        }
        c.addView(input)
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; layoutParams = lp(top = 18) }
        val cancel = button("Cancel", false) { d.dismiss() }
            .apply { layoutParams = LinearLayout.LayoutParams(0, dp(52), 1f).apply { rightMargin = dp(6) } }
        val save = button("Save", true) {
            prefs.name = input.text.toString().ifBlank { Wire.baseName() }
            d.dismiss()
            onNameChanged()
        }.apply { layoutParams = LinearLayout.LayoutParams(0, dp(52), 1f).apply { leftMargin = dp(6) } }
        row.addView(cancel); row.addView(save)
        c.addView(row)
        d.setContentView(c)
        d.window?.apply {
            setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
            setLayout((resources.displayMetrics.widthPixels * 0.88f).toInt(), WRAP)
            setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_VISIBLE)
        }
        d.show()
        input.requestFocus()
    }

    private fun onNameChanged() {
        if (receiverOn && receiver?.isBusy != true) { stopReceive(); startReceive() }
        showTab(tab)
    }

    private fun toggleReceive(on: Boolean) {
        if (on) {
            withPermissions(fail = { receiverOn = false; if (tab == 1) receiveScreen() }) { startReceive() }
        } else stopReceive()
    }

    private fun startReceive() {
        stopScan()
        receiverOn = true
        recvBusy = false; recvError = false; recvProgress = 0f; recvDetail = ""
        recvStatus = "Waiting for a sender…"
        val r = Receiver(this, recvCb, prefs, ::askAccept)
        r.dismissAsk = { askDialog?.dismiss(); askDialog = null }
        receiver = r
        r.start()
        if (tab == 1) receiveScreen()
    }

    private fun stopReceive() {
        receiver?.stop(); receiver = null
        receiverOn = false
        recvBusy = false; recvError = false; recvStatus = ""; recvProgress = 0f
        if (tab == 1) applyRecvState()
    }

    private val recvCb = object : Callbacks {
        override fun status(t: String) {
            ui.post {
                recvStatus = t
                recvError = t.startsWith("Failed")
                recvBusy = t.startsWith("Connect")
                if (!recvBusy) { recvProgress = 0f; recvDetail = "" }
                applyRecvState()
            }
        }

        override fun progress(done: Long, total: Long, speed: Double) {
            ui.post {
                recvBusy = true
                recvProgress = done.toFloat() / maxOf(total, 1L).toFloat()
                recvDetail = "${human(speed)}/s"
                recvStatus = "Receiving…  ${human(done)} of ${human(total)}"
                applyRecvState()
            }
        }

        override fun done(ok: Boolean, msg: String) {}
    }

    private fun askAccept(name: String, reply: (Boolean) -> Unit) {
        val d = Dialog(this)
        d.requestWindowFeature(Window.FEATURE_NO_TITLE)
        d.setCancelable(false)
        askDialog = d
        val c = column().apply {
            background = round(pal.card, dp(24).toFloat())
            setPadding(dp(22), dp(26), dp(22), dp(18))
        }
        c.addView(circleIcon("↓", 60, pal.accentSoft, pal.accent, 26f))
        c.addView(label("Incoming files", 20f, pal.text, true, true).apply { setPadding(0, dp(16), 0, dp(6)) })
        c.addView(label("$name wants to send you files.\n\nIf Android then asks to join a temporary network, tap Connect.",
            14f, pal.sub, false, true))
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; layoutParams = lp(top = 22) }
        val decline = button("Decline", false) { d.dismiss(); reply(false) }
            .apply { layoutParams = LinearLayout.LayoutParams(0, dp(52), 1f).apply { rightMargin = dp(6) } }
        val accept = button("Accept", true) { d.dismiss(); reply(true) }
            .apply { layoutParams = LinearLayout.LayoutParams(0, dp(52), 1f).apply { leftMargin = dp(6) } }
        row.addView(decline); row.addView(accept)
        c.addView(row)
        d.setContentView(c)
        d.window?.apply {
            setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
            setLayout((resources.displayMetrics.widthPixels * 0.88f).toInt(), WRAP)
        }
        d.show()
    }

    // ------------------------------------------------------------------ permissions & checks
    private fun needed(): List<String> {
        val p = ArrayList<String>()
        if (Build.VERSION.SDK_INT >= 31) {
            p += Manifest.permission.BLUETOOTH_SCAN
            p += Manifest.permission.BLUETOOTH_ADVERTISE
            p += Manifest.permission.BLUETOOTH_CONNECT
        }
        if (Build.VERSION.SDK_INT <= 32) {
            p += Manifest.permission.ACCESS_FINE_LOCATION
            p += Manifest.permission.ACCESS_COARSE_LOCATION
        }
        if (Build.VERSION.SDK_INT >= 33) p += Manifest.permission.NEARBY_WIFI_DEVICES
        return p
    }

    private fun hasPerms() = needed().all { checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }

    private fun withPermissions(fail: () -> Unit = {}, action: () -> Unit) {
        val missing = needed().filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isEmpty()) {
            val err = checkRadios()
            if (err != null) { toast(err); fail() } else action()
        } else {
            pending = action; pendingFail = fail
            requestPermissions(missing.toTypedArray(), 2)
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != 2) return
        val action = pending; val fail = pendingFail
        pending = null; pendingFail = null
        if (grantResults.isNotEmpty() && grantResults.all { it == PackageManager.PERMISSION_GRANTED }) {
            val err = checkRadios()
            if (err != null) { toast(err); fail?.invoke() } else action?.invoke()
        } else {
            toast("slopDrop needs the “Nearby devices” permission to find the other device.")
            fail?.invoke()
        }
    }

    private fun checkRadios(): String? {
        val bt = (getSystemService(BLUETOOTH_SERVICE) as BluetoothManager).adapter
            ?: return "This phone has no Bluetooth."
        if (!bt.isEnabled) return "Turn Bluetooth on first."
        val wm = applicationContext.getSystemService(WifiManager::class.java)
        if (!wm.isWifiEnabled) return "Turn Wi-Fi on first (you don't need to be connected to anything)."
        if (Build.VERSION.SDK_INT <= 32 && !getSystemService(LocationManager::class.java).isLocationEnabled)
            return "Turn Location on – Android requires it for nearby-device search on this version."
        return null
    }
}
