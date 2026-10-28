package com.tmd.android

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

/**
 * The launcher screen: everything the user must do *outside* this app before
 * downloads can work, and a hard gate on the one item that is not optional.
 *
 * Why this is a native Activity and not a page in the WebView: the HTML under
 * `module/templates` is shared verbatim with the macOS build and must stay
 * that way. Permission grants and vendor power-management settings are
 * Android-only concepts and would have no meaning there, so they live here,
 * in native views, and the WebView shell (MainActivity) never learns they
 * exist.
 *
 * The gate: without all-files access the download loop cannot create its save
 * tree, and every download would fail at the first write with an error buried
 * in the Python log. Rather than let the user discover that themselves, the
 * "enter" button refuses to leave this screen and says why.
 */
class OnboardingActivity : Activity() {

    companion object {
        private const val TAG = "Onboarding"
        private const val PREFS = "onboarding"
        private const val KEY_DONE = "completed"
        private const val REQ_LEGACY_STORAGE = 11

        private const val OK = "#1a7f37"
        private const val BAD = "#b3261e"
    }

    private lateinit var storageStatus: TextView
    private lateinit var storageButton: Button
    private lateinit var batteryStatus: TextView
    private lateinit var autoStartHint: TextView
    private lateinit var blockedNotice: TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Returning user who has already been through this and still holds the
        // permission: straight to the app. The flag alone is never enough -
        // all-files access can be revoked from Settings at any time, and then
        // the gate has to close again.
        if (hasCompleted() &&
            StorageBridge.hasAllFilesAccess(this) &&
            StorageBridge.saveRootProblem() == null
        ) {
            proceed()
            return
        }

        setContentView(buildView())
    }

    override fun onResume() {
        super.onResume()
        // The grant happens in another app; onResume is the only moment we
        // ever hear about it.
        refresh()
    }

    @Deprecated("Activity#onRequestPermissionsResult, kept for minSdk 24 parity")
    override fun onRequestPermissionsResult(
        requestCode: Int, permissions: Array<out String>, grantResults: IntArray,
    ) {
        @Suppress("DEPRECATION")
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQ_LEGACY_STORAGE) refresh()
    }

    // -------------------------------------------------------------- the view

    private fun buildView(): View {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(24), dp(28), dp(24), dp(28))
        }

        root.addView(title("开始之前"))
        root.addView(
            body(
                "这个应用把下载好的媒体文件写进手机的共享存储，备份、去重和断点续传都靠" +
                    "直接读写这些文件来完成。下面两件事只能由你在系统设置里完成，应用自己无权代劳。"
            )
        )

        // --- 1. storage -----------------------------------------------------
        root.addView(section("1. 所有文件访问权限（必需）"))
        root.addView(
            body(
                "授予后，下载的文件会保存在：\n${StorageBridge.saveRoot().absolutePath}\n\n" +
                    "你可以用任意文件管理器打开这个目录。未下载完的临时文件放在应用私有目录，" +
                    "不会出现在相册里。"
            )
        )
        storageStatus = status()
        root.addView(storageStatus)
        storageButton = button("去授权") { requestStorage() }
        root.addView(storageButton)

        // --- 2. power management -------------------------------------------
        root.addView(section("2. 电源管理（强烈建议）"))
        root.addView(
            body(
                "一加 / OPPO（ColorOS、氧OS）的省电策略会在息屏或切后台一段时间后" +
                    "直接杀掉应用进程——即使下载正在前台服务里运行。这是系统行为，" +
                    "应用代码无法阻止，也没有任何接口可以绕过，只能由你在系统设置里放行。\n\n" +
                    "请把本应用设置为「电池 → 不受限制 / 允许后台运行」，并在「自启动管理」里允许自启动。"
            )
        )
        batteryStatus = status()
        root.addView(batteryStatus)
        root.addView(button("打开电池设置") { openBattery() })
        root.addView(button("打开自启动管理") { openAutoStart() })
        autoStartHint = body("")
        autoStartHint.visibility = View.GONE
        root.addView(autoStartHint)

        // --- gate -----------------------------------------------------------
        blockedNotice = status()
        blockedNotice.visibility = View.GONE
        root.addView(blockedNotice)

        root.addView(button("进入应用") { enter() }.apply {
            setTypeface(null, Typeface.BOLD)
        })

        return ScrollView(this).apply {
            addView(root, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        }
    }

    private fun refresh() {
        val storage = StorageBridge.hasAllFilesAccess(this)
        // Deliberately on the main thread: one mkdirs plus a two-byte write on
        // a screen that is doing nothing else, and the result has to be known
        // before the button below is drawn.
        val problem = if (storage) StorageBridge.saveRootProblem() else null
        storageStatus.text = when {
            !storage -> "✗ 尚未授权"
            problem != null -> "✗ 已授权，但保存目录不可写：$problem"
            else -> "✓ 已授予所有文件访问权限，保存目录可写"
        }
        storageStatus.setTextColor(
            Color.parseColor(if (storage && problem == null) OK else BAD)
        )
        storageButton.text = if (storage) "重新检查 / 修改授权" else "去授权"

        val battery = StorageBridge.isBatteryUnrestricted(this)
        batteryStatus.text =
            if (battery) "✓ 已不受电池优化限制" else "✗ 仍受电池优化限制（下载可能被系统中断）"
        batteryStatus.setTextColor(Color.parseColor(if (battery) OK else BAD))

        if (storage && problem == null) blockedNotice.visibility = View.GONE
    }

    // ------------------------------------------------------------- the gate

    /**
     * Requirement with teeth: a denied permission never falls through.
     *
     * A download that silently fails leaves the user with nothing to go on, so
     * the screen stays put and states the reason both inline and in a dialog.
     */
    private fun enter() {
        if (!StorageBridge.hasAllFilesAccess(this)) {
            blockedNotice.text =
                "✗ 无法进入：尚未获得「所有文件访问权限」。\n" +
                    "没有这个权限，应用无法创建保存目录，所有下载都会失败。"
            blockedNotice.setTextColor(Color.parseColor(BAD))
            blockedNotice.visibility = View.VISIBLE
            AlertDialog.Builder(this)
                .setTitle("缺少存储权限")
                .setMessage(
                    "应用需要「所有文件访问权限」才能把文件写入\n" +
                        "${StorageBridge.saveRoot().absolutePath}\n\n" +
                        "在未授权的情况下进入主界面，每一个下载任务都会在写文件时失败，" +
                        "而界面上看不出原因。所以这里不会放行。\n\n" +
                        "请点「去授权」，在系统设置中为本应用打开该开关后返回。"
                )
                .setPositiveButton("去授权") { _, _ -> requestStorage() }
                .setNegativeButton("取消", null)
                .show()
            return
        }
        // Granted but unwritable: same rule, same refusal. Letting this
        // through would produce exactly the silent download failure the
        // permission gate exists to prevent.
        val problem = StorageBridge.saveRootProblem()
        if (problem != null) {
            blockedNotice.text = "✗ 无法进入：保存目录不可写。\n$problem"
            blockedNotice.setTextColor(Color.parseColor(BAD))
            blockedNotice.visibility = View.VISIBLE
            explain("保存目录不可写", "权限已授予，但仍无法写入保存目录：\n$problem\n\n" +
                "请确认存储空间未满、共享存储已挂载，然后重试。")
            return
        }
        getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit().putBoolean(KEY_DONE, true).apply()
        proceed()
    }

    private fun proceed() {
        startActivity(Intent(this, MainActivity::class.java))
        // finish() so Back from the WebView leaves the app rather than
        // bouncing through onboarding again.
        finish()
    }

    private fun hasCompleted(): Boolean =
        getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_DONE, false)

    // ------------------------------------------------------- system screens

    private fun requestStorage() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            // Pre-scoped-storage: a plain runtime permission is the whole of it.
            requestPermissions(
                arrayOf(android.Manifest.permission.WRITE_EXTERNAL_STORAGE),
                REQ_LEGACY_STORAGE,
            )
            return
        }
        val intent = StorageBridge.allFilesAccessIntent(this)
        if (intent == null || !launch(intent)) {
            explain(
                "无法自动跳转",
                "请手动打开：设置 → 应用 → ${applicationInfo.loadLabel(packageManager)} → 权限 → " +
                    "文件和媒体 → 允许管理所有文件。"
            )
        }
    }

    private fun openBattery() {
        val intent = StorageBridge.batteryOptimizationIntent(this)
        if (intent == null || !launch(intent)) {
            explain(
                "无法自动跳转",
                "请手动打开：设置 → 电池 → 耗电管理 / 后台运行 → 找到本应用 → 选择「不受限制」。"
            )
        }
    }

    /**
     * Auto-start has no AOSP Intent at all, so a missing vendor screen is the
     * expected case on most devices, not an error. The instruction below is
     * what a OnePlus user needs; on a ROM without the concept there is simply
     * nothing to do.
     */
    private fun openAutoStart() {
        val intent = StorageBridge.autoStartIntent(this)
        if (intent == null || !launch(intent)) {
            autoStartHint.text =
                "本机未找到「自启动管理」页面（不同厂商 ROM 的入口不同，部分系统没有这一项）。\n" +
                    "一加 / OPPO 请手动打开：设置 → 应用管理 → 自启动管理 → 允许本应用自启动；" +
                    "并在最近任务界面长按本应用卡片，选择「锁定」防止被清理。"
            autoStartHint.setTextColor(Color.parseColor(BAD))
            autoStartHint.visibility = View.VISIBLE
        } else {
            autoStartHint.visibility = View.GONE
        }
    }

    /**
     * resolveActivity succeeding does not guarantee the launch succeeds - a
     * component can still be permission-guarded or disabled by the ROM - so
     * every vendor Intent is fired inside a catch. Returning false lets the
     * caller fall back to printed instructions.
     */
    private fun launch(intent: Intent): Boolean = try {
        startActivity(intent)
        true
    } catch (t: Throwable) {
        Log.w(TAG, "settings intent failed: ${intent.component ?: intent.action}: $t")
        false
    }

    private fun explain(title: String, message: String) {
        AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(message)
            .setPositiveButton(android.R.string.ok, null)
            .show()
    }

    // ------------------------------------------------------------- view bits

    private fun dp(value: Int): Int = TypedValue.applyDimension(
        TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), resources.displayMetrics
    ).toInt()

    private fun rowParams() = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT)
        .apply { topMargin = dp(8) }

    private fun title(text: String) = TextView(this).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 22f)
        setTypeface(null, Typeface.BOLD)
        gravity = Gravity.CENTER_HORIZONTAL
        layoutParams = rowParams()
    }

    private fun section(text: String) = TextView(this).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 17f)
        setTypeface(null, Typeface.BOLD)
        layoutParams = rowParams().apply { topMargin = dp(24) }
    }

    private fun body(text: String) = TextView(this).apply {
        this.text = text
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
        setLineSpacing(dp(4).toFloat(), 1f)
        layoutParams = rowParams()
    }

    private fun status() = TextView(this).apply {
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
        setTypeface(null, Typeface.BOLD)
        layoutParams = rowParams().apply { topMargin = dp(12) }
    }

    private fun button(text: String, onClick: () -> Unit) = Button(this).apply {
        this.text = text
        setOnClickListener { onClick() }
        layoutParams = rowParams()
    }
}
