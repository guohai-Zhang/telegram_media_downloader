package com.tmd.android

import android.provider.MediaStore
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Exercises the real completion chain on a device: the Python download loop's
 * `_move_to_download_path` -> `app.on_file_saved` -> `MediaScanner` ->
 * `StorageBridge.scanFile` -> MediaStore, with no Telegram credentials.
 *
 * The file is planted rather than downloaded, so this proves the registration
 * and the de-duplication, not the Telegram transfer that precedes them.
 */
@RunWith(AndroidJUnit4::class)
class MediaScanInstrumentedTest {

    @Test
    fun completedFileIsRegisteredExactlyOnce() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        if (!Python.isStarted()) Python.start(AndroidPlatform(context))
        val py = Python.getInstance()

        val main = py.getModule("android_main")
        main.callAttr("enable_media_scan", context)

        val downloader = py.getModule("media_downloader")
        val name = "tmd_probe_${System.currentTimeMillis()}.mp4"
        StorageBridge.saveRoot().mkdirs()
        val finalFile = File(StorageBridge.saveRoot(), name)

        // Twice, as a resumed-then-completed download and a plain re-download
        // both would: the second move must not add a second MediaStore row.
        repeat(2) {
            val temp = File(context.cacheDir, name)
            temp.writeBytes(MINIMAL_MP4)
            downloader.callAttr(
                "_move_to_download_path", temp.absolutePath, finalFile.absolutePath
            )
        }

        Thread.sleep(5000) // the system scanner is asynchronous

        val rows = mutableListOf<String>()
        context.contentResolver.query(
            MediaStore.Files.getContentUri("external"),
            arrayOf(MediaStore.MediaColumns.DATA),
            "${MediaStore.MediaColumns.DATA} = ?",
            arrayOf(finalFile.absolutePath),
            null,
        )?.use { c -> while (c.moveToNext()) rows.add(c.getString(0)) }

        assertEquals("expected exactly one MediaStore row: $rows", 1, rows.size)
    }

    companion object {
        /** A tiny but structurally valid MP4 the scanner will index. */
        private val MINIMAL_MP4: ByteArray = android.util.Base64.decode(
            "AAAAHGZ0eXBtcDQyAAAAAG1wNDJpc29tYXZjMQAAAAhmcmVlAAAACG1kYXQ=",
            android.util.Base64.DEFAULT,
        )
    }
}
