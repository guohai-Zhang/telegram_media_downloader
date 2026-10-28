package com.tmd.android

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.PowerManager
import android.provider.Settings
import java.io.File

/**
 * The single place where Android's storage model is translated into the paths
 * the Python side understands, plus the system screens the user has to visit
 * for the app to work at all.
 *
 * Nothing here is imported by business code. `module/platform_paths.py` takes
 * a plain map of directories and the rest of the Python side only ever sees
 * ordinary filesystem paths, so the download loop, the backup tab and the
 * media index keep working byte for byte as they do on macOS.
 *
 * ## Why all-files access and not MediaStore
 *
 * A large part of the existing logic reads the save tree *by path*:
 * `module/saved_backup.py` walks it with `os.listdir`/`os.path.getsize` and
 * then opens the files; `module/media_index.py` scans it to decide what is a
 * duplicate and what was skipped; `module/app.py:get_file_save_path` builds a
 * nested `chat_title/media_datetime` tree. MediaStore has no equivalent of an
 * app-defined nested directory tree that can be enumerated and re-opened by
 * path, so making it canonical would mean rewriting all of that path-free -
 * exactly the kind of platform leakage into business code this project rules
 * out. All-files access lets that code run unchanged.
 *
 * The app is sideload-only (publishing to an app store is an explicit
 * non-goal), so the permission's distribution cost does not apply.
 */
object StorageBridge {

    /** Shown to the user and used as the root of the save tree. */
    private const val SAVE_DIR_NAME = "TelegramMediaDownloader"

    // ------------------------------------------------------------ permission

    /**
     * True when the app may read and write the shared storage tree by path.
     *
     * Two different mechanisms, because they are two different OS eras:
     *  - API 30+ (R): MANAGE_EXTERNAL_STORAGE, an appop the user toggles on a
     *    dedicated settings screen. A manifest declaration grants nothing;
     *    only `isExternalStorageManager()` tells the truth.
     *  - API 24-29: scoped storage does not exist yet and plain
     *    WRITE_EXTERNAL_STORAGE already gives path access to the whole
     *    volume, so the runtime grant is the equivalent check.
     */
    @JvmStatic
    fun hasAllFilesAccess(context: Context): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            Environment.isExternalStorageManager()
        } else {
            context.checkSelfPermission(
                android.Manifest.permission.WRITE_EXTERNAL_STORAGE
            ) == PackageManager.PERMISSION_GRANTED
        }
    }

    /**
     * The settings screen that grants all-files access, or null if this device
     * has none that resolves.
     *
     * The per-app variant (`..._MANAGE_APP_ALL_FILES_ACCESS_PERMISSION`) lands
     * straight on this app's toggle. Some builds - notably a few heavily
     * skinned ROMs and some emulator images - do not implement it, so the
     * device-wide list is tried next and the app details page last. Every
     * candidate is resolved against the PackageManager before it is returned:
     * firing an unresolvable Intent throws ActivityNotFoundException, which on
     * an onboarding screen is strictly worse than a printed instruction.
     */
    @JvmStatic
    fun allFilesAccessIntent(context: Context): Intent? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return null
        val pkg = Uri.parse("package:${context.packageName}")
        return firstResolvable(
            context,
            Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, pkg),
            Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION),
            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, pkg),
        )
    }

    // ------------------------------------------------------ power management

    /** True when the app is already exempt from Doze/App Standby. */
    @JvmStatic
    fun isBatteryUnrestricted(context: Context): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true
        val pm = context.getSystemService(PowerManager::class.java) ?: return true
        return pm.isIgnoringBatteryOptimizations(context.packageName)
    }

    /**
     * The screen for lifting battery restrictions, or null if none resolves.
     *
     * `ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS` is a one-tap system dialog
     * and needs REQUEST_IGNORE_BATTERY_OPTIMIZATIONS in the manifest. It is
     * restricted on Google Play, which does not apply here: this build is
     * sideloaded. If the ROM has removed it (some do), the user is sent to the
     * optimization list and finds the app there by hand.
     *
     * There is deliberately no third fallback to ACTION_APPLICATION_DETAILS_
     * SETTINGS. That Intent always resolves, so adding it would guarantee this
     * function never returns null - and a button labelled "open battery
     * settings" would silently land the user on the generic app info page
     * with no explanation of what to do there. Returning null instead lets the
     * caller print the manual path, which is more use than the wrong screen.
     */
    @JvmStatic
    fun batteryOptimizationIntent(context: Context): Intent? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return null
        val pkg = Uri.parse("package:${context.packageName}")
        return firstResolvable(
            context,
            Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, pkg),
            Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS),
        )
    }

    /**
     * The vendor "auto-start" / "startup manager" screen, or null.
     *
     * This has no AOSP equivalent whatsoever - it is a per-OEM Activity in a
     * per-OEM package, undocumented, and renamed between ROM versions. The
     * target device for this project is a OnePlus, so the OxygenOS/ColorOS
     * components come first; the rest are the well-known equivalents on the
     * other ROMs that kill background work the same way.
     *
     * Every candidate is probed with resolveActivity before use. Hardcoding a
     * ColorOS component and letting it throw ActivityNotFoundException on a
     * Pixel would be worse than showing nothing, so when none resolves the
     * caller prints manual instructions instead.
     *
     * Note that even an exported-looking component can be guarded by a
     * permission, so the launch itself is still wrapped in a try/catch at the
     * call site: resolveActivity succeeding is necessary, not sufficient.
     *
     * IMPORTANT: every package named below must also appear in the <queries>
     * element of AndroidManifest.xml. From Android 11 / targetSdk 30 onwards,
     * resolveActivity against an undeclared package returns null whether or
     * not the app is installed, so a candidate missing from <queries> is dead
     * code that fails silently - and invisibly on an AOSP emulator, where
     * null is the correct answer anyway.
     */
    @JvmStatic
    fun autoStartIntent(context: Context): Intent? {
        val candidates = listOf(
            // OnePlus / OPPO, ColorOS 11 and earlier, and OxygenOS 12+ which
            // reuses the ColorOS security centre.
            "com.coloros.safecenter" to "com.coloros.safecenter.permission.startup.StartupAppListActivity",
            "com.coloros.safecenter" to "com.coloros.safecenter.startupapp.StartupAppListActivity",
            // ColorOS 13+/OxygenOS 13+ moved it into the OPlus battery app.
            "com.oplus.battery" to "com.oplus.powermanager.fuelgaue.PowerUsageModelActivity",
            "com.oppo.safe" to "com.oppo.safe.permission.startup.StartupAppListActivity",
            // Other vendors with the same class of killer.
            "com.miui.securitycenter" to "com.miui.permcenter.autostart.AutoStartManagementActivity",
            "com.huawei.systemmanager" to "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity",
            "com.vivo.permissionmanager" to "com.vivo.permissionmanager.activity.BgStartUpManagerActivity",
            "com.samsung.android.lool" to "com.samsung.android.sm.ui.battery.BatteryActivity",
        )
        for ((pkg, cls) in candidates) {
            val intent = Intent().setComponent(ComponentName(pkg, cls))
            if (resolves(context, intent)) return intent
        }
        return null
    }

    private fun firstResolvable(context: Context, vararg intents: Intent): Intent? =
        intents.firstOrNull { resolves(context, it) }

    @Suppress("DEPRECATION")
    private fun resolves(context: Context, intent: Intent): Boolean =
        context.packageManager.resolveActivity(intent, PackageManager.MATCH_DEFAULT_ONLY) != null

    // ----------------------------------------------------------------- paths

    /**
     * Directories to hand to `android_main.start()`.
     *
     * The keys are exactly the `module.platform_paths.Paths` field names. An
     * unknown key raises KeyError on the Python side - deliberately, so that a
     * typo on this side fails loudly instead of quietly writing to a macOS
     * default.
     *
     * Layout:
     *  - `save_path`  shared storage, `/sdcard/TelegramMediaDownloader`. An
     *    ordinary directory the user can reach from any file manager, and the
     *    only one of the four outside app-private storage.
     *  - `temp_dir`   app-private, under data_dir. Half-written downloads must
     *    never be visible to the media scanner, or the gallery fills with
     *    truncated video; keeping them off shared storage is what guarantees
     *    that, and filesDir does it exactly as well as cacheDir did.
     *    NOT getCacheDir(): resume depends on partial files and their
     *    `.part.json` markers surviving between process deaths, and the cache
     *    directory is the one app-private directory the system is licensed to
     *    purge under storage pressure - and the one that Settings -> Storage
     *    -> Clear Cache and every OEM 「清理加速」 button wipes. Under
     *    data_dir it also keeps the layout to three roots instead of four.
     *  - `data_dir`   app-private. Holds the session file and the database -
     *    a Telegram session is a credential and does not belong on a volume
     *    every app with this same permission can read.
     *  - `log_dir`    app-private, under data_dir, for the same reason.
     *
     * ## Single source of truth
     *
     * This function is a pure function of the install: same device, same
     * result, every time. `DownloadService` therefore calls it directly on
     * every start, including the START_STICKY restart where the Intent (and
     * so any extras) is null. There is no second copy of this map anywhere
     * and nothing to lose on a restart.
     *
     * If a save-directory picker is ever added, that invariant is what must be
     * preserved: persist the choice *inside this function* (SharedPreferences,
     * read here) rather than passing it through an Intent extra. A path that
     * only exists in an extra is silently replaced by the default on the first
     * sticky restart, and the user's downloads land in the wrong place with no
     * error anywhere.
     */
    @JvmStatic
    fun pathOverrides(context: Context): HashMap<String, String> {
        val dataDir = File(context.filesDir, "tmd")
        return hashMapOf(
            "data_dir" to dataDir.absolutePath,
            "save_path" to saveRoot().absolutePath,
            "temp_dir" to File(dataDir, "temp").absolutePath,
            "log_dir" to File(dataDir, "log").absolutePath,
        )
    }

    /**
     * Create the save directory and prove it is writable, returning the reason
     * it is not, or null on success.
     *
     * The appop bit is necessary but not sufficient: the volume can be
     * unmounted, and a few ROMs report the grant while still refusing writes.
     * Neither `platform_paths.resolve` nor `android_main.start` creates
     * save_path - that happens at the first download, matching the desktop -
     * so without this probe the very first evidence that storage does not work
     * would be a failed download with the reason buried in the Python log.
     * Probing here turns that into a message on the onboarding screen.
     */
    @JvmStatic
    fun saveRootProblem(): String? {
        val root = saveRoot()
        return try {
            if (!root.isDirectory && !root.mkdirs()) {
                return "无法创建目录 ${root.absolutePath}"
            }
            val probe = File(root, ".tmd_write_check")
            probe.writeText("ok")
            probe.delete()
            null
        } catch (t: Throwable) {
            "无法写入 ${root.absolutePath}：$t"
        }
    }

    /**
     * The user-visible save directory.
     *
     * DEPRECATION: getExternalStorageDirectory() is deprecated precisely
     * because it is meaningless without all-files access - which is the
     * permission this screen exists to obtain. With it granted, this is the
     * path a file manager shows, and it is what makes the downloads findable
     * without the app.
     */
    @Suppress("DEPRECATION")
    @JvmStatic
    fun saveRoot(): File = File(Environment.getExternalStorageDirectory(), SAVE_DIR_NAME)

    // ---------------------------------------------------------- media index

    /**
     * Register one finished file with the system media library.
     *
     * Writing a file into shared storage by path does not add it to
     * MediaStore - the index is only updated for writes that go through the
     * MediaStore API or for files the scanner is told about. Without this
     * call the downloads exist on disk but no gallery or video player can
     * see them, which is precisely what the user asked not to happen.
     *
     * `MediaScannerConnection.scanFile` is asynchronous: it hands the path to
     * the system scanner service and returns. The scanner reads the file to
     * determine its MIME type, so passing null for mimeTypes is correct here
     * - the extension-based guess the app could make would be worse. Calling
     * it twice for the same path updates the existing row rather than adding
     * a second one, so this is idempotent even without the Python-side
     * de-duplication; that de-duplication exists to avoid the needless IPC
     * and re-read, not to keep the index correct.
     *
     * Called from Python through `android_main.enable_media_scan`, which is
     * the only place that knows this object exists. Business code never does.
     */
    @JvmStatic
    fun scanFile(context: Context, path: String) {
        MediaScannerConnection.scanFile(
            context.applicationContext, arrayOf(path), null, null
        )
    }
}
