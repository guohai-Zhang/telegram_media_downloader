package com.tmd.android

import android.provider.MediaStore
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Exercises the real completion chain on a device: the Python download loop's
 * `_move_to_download_path` -> `app.on_file_saved` -> `MediaScanner` ->
 * `StorageBridge.scanFile` -> MediaStore, with no Telegram credentials.
 *
 * The file is planted rather than downloaded, so this proves the registration
 * and the de-duplication of it, not the Telegram transfer that precedes them.
 *
 * PRECONDITION: the app must hold all-files access, since the test writes into
 * the shared save tree the same way a download would. Grant it with
 * `adb shell appops set com.tmd.android MANAGE_EXTERNAL_STORAGE allow`; the
 * test asserts it rather than failing later inside `shutil.move`.
 *
 * Everything it creates - the file and its MediaStore row - is removed again,
 * so running it on a real device does not leave junk in the user's gallery.
 */
@RunWith(AndroidJUnit4::class)
class MediaScanInstrumentedTest {

    @Test
    fun completedFileIsRegisteredOnceAndScannedOnce() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        assertTrue(
            "grant MANAGE_EXTERNAL_STORAGE before running this test",
            StorageBridge.hasAllFilesAccess(context),
        )
        if (!Python.isStarted()) Python.start(AndroidPlatform(context))
        val py = Python.getInstance()

        // The production wiring, not a stand-in: this is the same call
        // DownloadService makes after booting Python.
        py.getModule("android_main").callAttr("enable_media_scan", context)

        // Count what actually reaches StorageBridge.scanFile by wrapping the
        // registration the adapter installed. Counting completions instead
        // would prove nothing: two moves of identical bytes produce one
        // MediaStore row whether or not the de-duplication exists, because a
        // re-scan updates the existing row.
        val globals = py.builtins.callAttr("dict")
        globals.callAttr("__setitem__", "ctx", context)
        py.builtins.callAttr("exec", COUNTING_WRAPPER, globals)
        val scanCalls = globals.callAttr("get", "calls")

        val downloader = py.getModule("media_downloader")
        val name = "tmd_probe_${System.currentTimeMillis()}.mp4"
        assertTrue(StorageBridge.saveRoot().isDirectory || StorageBridge.saveRoot().mkdirs())
        val finalFile = File(StorageBridge.saveRoot(), name)

        try {
            // Twice, as a resumed-then-completed download and a plain
            // re-download of the same media both would: identical bytes, same
            // final path. The second one must be suppressed.
            repeat(2) {
                val temp = File(context.cacheDir, name)
                temp.writeBytes(MINIMAL_MP4)
                temp.setLastModified(FIXED_MTIME)
                downloader.callAttr(
                    "_move_to_download_path", temp.absolutePath, finalFile.absolutePath
                )
            }

            val rows = awaitMediaStoreRows(context, finalFile.absolutePath)
            // Logged because the cleanup below removes the row again, so this
            // is the only trace left of what MediaStore actually held.
            android.util.Log.i("MediaScanTest", "mediastore rows=$rows")
            assertEquals("expected exactly one MediaStore row: $rows", 1, rows.size)
            assertEquals(
                "expected exactly one scan for two identical completions",
                1,
                scanCalls.callAttr("__len__").toInt(),
            )
        } finally {
            finalFile.delete()
            context.contentResolver.delete(
                MediaStore.Files.getContentUri("external"),
                "${MediaStore.MediaColumns.DATA} = ?",
                arrayOf(finalFile.absolutePath),
            )
        }
    }

    /** Poll MediaStore: the system scanner runs asynchronously. */
    private fun awaitMediaStoreRows(
        context: android.content.Context,
        path: String,
    ): List<String> {
        val deadline = System.currentTimeMillis() + 15_000
        var rows = queryRows(context, path)
        while (rows.isEmpty() && System.currentTimeMillis() < deadline) {
            Thread.sleep(250)
            rows = queryRows(context, path)
        }
        return rows
    }

    private fun queryRows(context: android.content.Context, path: String): List<String> {
        val rows = mutableListOf<String>()
        context.contentResolver.query(
            MediaStore.Files.getContentUri("external"),
            arrayOf(MediaStore.MediaColumns.DATA),
            "${MediaStore.MediaColumns.DATA} = ?",
            arrayOf(path),
            null,
        )?.use { c -> while (c.moveToNext()) rows.add(c.getString(0)) }
        return rows
    }

    companion object {
        /** A tiny but structurally valid MP4 the scanner will index. */
        private val MINIMAL_MP4: ByteArray = android.util.Base64.decode(
            "AAAAHGZ0eXBtcDQyAAAAAG1wNDJpc29tYXZjMQAAAAhmcmVlAAAACG1kYXQ=",
            android.util.Base64.DEFAULT,
        )

        /**
         * Both copies carry the same mtime, as a re-download of unchanged
         * media effectively does: the de-duplication is keyed on file
         * identity (path, size, mtime), so a differing mtime would be a
         * *different* version and would correctly scan again.
         */
        private const val FIXED_MTIME = 1_600_000_000_000L

        /**
         * Wraps the registration callable inside the MediaScanner the adapter
         * built, so the test can count real scans while the production object
         * keeps doing the de-duplication under test.
         */
        private val COUNTING_WRAPPER = """
            import media_downloader
            scanner = media_downloader.app.on_file_saved
            inner = scanner._scan
            calls = []
            def counting(path):
                calls.append(path)
                inner(path)
            scanner._scan = counting
        """.trimIndent()
    }
}
