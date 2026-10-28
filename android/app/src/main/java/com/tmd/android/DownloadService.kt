package com.tmd.android

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.util.Log
import androidx.localbroadcastmanager.content.LocalBroadcastManager
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

/**
 * Hosts the Python side - the Flask server and the download loop - for as long
 * as downloads are running, independently of any Activity.
 *
 * Everything about this class exists to satisfy one requirement: once a
 * download has started, leaving the app or locking the screen must not stop
 * it. Android only keeps a process alive for that if the work runs in a
 * foreground service with an ongoing notification, so that is what this is.
 *
 * The Python interpreter is a per-process singleton, so the service and the
 * Activity necessarily share a process. That is what makes the in-process
 * handoff of the port and token below possible - and correct.
 */
class DownloadService : Service() {

    companion object {
        private const val TAG = "DownloadService"

        private const val CHANNEL_ID = "downloads"
        private const val NOTIFICATION_ID = 1

        /**
         * LocalBroadcastManager action carrying the booted server's endpoint.
         *
         * LocalBroadcastManager never leaves the process, so the token cannot
         * be read by a co-resident app - unlike an implicit system broadcast.
         * This matters more than usual here: under `require_token_everywhere`
         * the token guards every route, so knowing it is the whole of the
         * access control between another app and the download list.
         */
        const val ACTION_ENDPOINT = "com.tmd.android.DOWNLOAD_SERVICE_ENDPOINT"

        /**
         * Delivered by the notification's 「停止」 action, and only by it.
         *
         * This is NOT the hazard onTaskRemoved guards against. Swiping the
         * app away must never stop downloads; pressing a button labelled
         * 「停止」 is a deliberate request from the user, which is the quit
         * path the desktop has (`gui_main.py`'s QUIT_CONFIRM_MESSAGE) and
         * this app otherwise lacked - without it the only way out was
         * Settings -> Force stop.
         */
        const val ACTION_STOP = "com.tmd.android.DOWNLOAD_SERVICE_STOP"
        const val EXTRA_PORT = "port"
        const val EXTRA_TOKEN = "token"
        const val EXTRA_ERROR = "error"

        /** Set once the Python side has booted; read by late-arriving Activities. */
        @JvmStatic
        @Volatile
        var endpoint: Endpoint? = null
            private set

        /** Start (or re-signal) the service. */
        @JvmStatic
        fun start(context: Context) {
            val intent = Intent(context, DownloadService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }
    }

    /** The loopback address of the booted web server, plus its per-launch token. */
    data class Endpoint(val port: Int, val token: String)

    /** Guards against a second onStartCommand booting Python twice. */
    private var booting = false

    /**
     * Progress is polled off the main thread: reading it crosses into Python
     * and takes the GIL, which the download loop holds in bursts. Doing that
     * on the main looper would risk an ANR.
     */
    private lateinit var worker: Handler
    private lateinit var workerThread: HandlerThread

    private var notificationText = "正在准备下载服务"

    override fun onCreate() {
        super.onCreate()
        createChannel()
        workerThread = HandlerThread("download-notify").also { it.start() }
        worker = Handler(workerThread.looper)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Must come first and within a few seconds of the start request, or
        // the system kills the service with a ForegroundServiceDidNotStart
        // crash. Booting Python takes far longer than that, so the
        // notification goes up before any of that work begins.
        goForeground()

        if (intent?.action == ACTION_STOP) {
            // Off the main looper: hasActiveDownload() crosses into Python and
            // takes the GIL, which a running download holds in bursts. Same
            // ANR reasoning as readProgress() (see the worker comment above).
            // stopForeground/stopSelf are safe from any thread.
            worker.post { stopIfIdle() }
            return START_STICKY
        }

        if (!booting) {
            booting = true
            // The paths are NOT carried in the Intent. A null intent means the
            // system restarted us after reclaiming the process (START_STICKY)
            // and there is no extras bundle then; anything that travelled as
            // an extra would silently revert to a default on that path, and
            // downloads would land somewhere other than where the user was
            // told they would - with no error anywhere.
            //
            // Instead there is exactly one source for the map, StorageBridge,
            // and it is consulted here identically on a first start and on a
            // sticky restart. `intent` is deliberately unused for paths.
            worker.post { boot(StorageBridge.pathOverrides(this)) }
        }

        // START_STICKY: if Android reclaims the process under memory pressure
        // while downloads are outstanding, bring the service back.
        return START_STICKY
    }

    /**
     * Activity destruction must not kill the service.
     *
     * This override is the heart of the task. Swiping the app off the recents
     * screen delivers onTaskRemoved; the default implementation already leaves
     * the service running, but it is overridden explicitly so that nobody
     * later "fixes" this by adding a stopSelf() here. Downloads keep running
     * until they finish or the user stops them from the UI.
     *
     * The notification's 「停止」 action (ACTION_STOP / stopIfIdle) does call
     * stopSelf, and that is not a contradiction: it is an explicit request
     * from the user on an idle service. What is forbidden is stopping because
     * the *task* went away, which says nothing about the downloads.
     */
    override fun onTaskRemoved(rootIntent: Intent?) {
        Log.i(TAG, "task removed; service stays up so downloads continue")
        // Deliberately no stopSelf() and no super call that would stop us.
    }

    override fun onDestroy() {
        worker.removeCallbacksAndMessages(null)
        workerThread.quitSafely()
        super.onDestroy()
    }

    /** Not a bound service: the endpoint travels by local broadcast instead. */
    override fun onBind(intent: Intent?): IBinder? = null

    // ---------------------------------------------------------------- boot

    private fun boot(overrides: HashMap<String, String>) {
        try {
            // `android_main.start` is not idempotent - it binds a port and
            // spins up an asyncio loop - so a service instance that comes up
            // in a process where Python is already serving (the user stopped
            // the service from the notification and then reopened the app)
            // re-announces the live endpoint instead of booting a second one.
            endpoint?.let { live ->
                Log.i(TAG, "python already up on 127.0.0.1:${live.port}; reusing")
                broadcast(Intent(ACTION_ENDPOINT)
                    .putExtra(EXTRA_PORT, live.port)
                    .putExtra(EXTRA_TOKEN, live.token))
                notificationText = "等待下载任务"
                updateNotification()
                scheduleProgressPoll()
                return
            }
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(this))
            }
            val py = Python.getInstance()
            val main = py.getModule("android_main")
            // Chaquopy passes a java.util.Map through as a Java object proxy,
            // not as a dict, and platform_paths.resolve does dict(overrides).
            // So the dict is built on the Python side, key by key.
            val pyOverrides = py.builtins.callAttr("dict")
            for ((key, value) in overrides) {
                pyOverrides.callAttr("__setitem__", key, value)
            }
            val port = main.callAttr("start", pyOverrides).toInt()
            val token = main.callAttr("token").toString()
            // After start, because it needs the Application object start
            // creates. Downloads only begin on a request from the UI, which
            // cannot arrive before the endpoint is broadcast below, so the
            // hook is always in place before the first file is saved.
            main.callAttr("enable_media_scan", this)

            endpoint = Endpoint(port, token)
            Log.i(TAG, "python up on 127.0.0.1:$port")
            broadcast(Intent(ACTION_ENDPOINT)
                .putExtra(EXTRA_PORT, port)
                .putExtra(EXTRA_TOKEN, token))

            notificationText = "等待下载任务"
            updateNotification()
            scheduleProgressPoll()
        } catch (t: Throwable) {
            Log.e(TAG, "python failed to start", t)
            // Without this the failure is terminal for the install: `booting`
            // would stay true, every later onStartCommand would skip the boot
            // and the service would sit in the foreground showing the failure
            // forever, with Settings -> Force stop the only way out.
            booting = false
            notificationText = "下载服务启动失败"
            updateNotification()
            broadcast(Intent(ACTION_ENDPOINT).putExtra(EXTRA_ERROR, t.toString()))
        }
    }

    // ------------------------------------------------------------ shutdown

    /**
     * Honour the notification's 「停止」 action, unless a download is running.
     *
     * Refusing while a transfer is in flight keeps the central requirement
     * intact: nothing short of a deliberate stop on an idle service takes the
     * foreground notification down, and the one accidental gesture that used
     * to be dangerous - swiping the app off recents - never reaches here at
     * all (see onTaskRemoved).
     */
    private fun stopIfIdle() {
        if (hasActiveDownload()) {
            Log.i(TAG, "stop requested while downloading; refused")
            notificationText = "正在下载，先在界面上停止任务"
            updateNotification()
            return
        }
        Log.i(TAG, "stop requested by the user; leaving the foreground")
        worker.removeCallbacksAndMessages(null)
        @Suppress("DEPRECATION")
        stopForeground(true)
        stopSelf()
    }

    /** True if any tracked download still has bytes outstanding. */
    private fun hasActiveDownload(): Boolean {
        return try {
            val results = Python.getInstance()
                .getModule("module.download_stat")
                .callAttr("get_download_result")
            results.asMap().values.any { messages ->
                messages.asMap().values.any { record ->
                    val downloaded = record.callAttr("get", "down_byte")?.toLong() ?: 0L
                    val size = record.callAttr("get", "total_size")?.toLong() ?: 0L
                    // A record whose size is not known yet counts as idle on
                    // purpose: the opposite reading would let one stale
                    // zero-size record block the stop button for the life of
                    // the install, which is the hole this whole action is
                    // here to close. Stopping the service does not abort an
                    // in-flight transfer anyway - it drops the foreground
                    // protection, and the user asked for exactly that.
                    size > 0L && downloaded < size
                }
            }
        } catch (t: Throwable) {
            // Python unreachable (it never booted, or it is wedged) means
            // there is certainly nothing to protect, and this request is the
            // user's only alternative to Settings -> Force stop.
            Log.d(TAG, "active-download check failed, treating as idle: $t")
            false
        }
    }

    private fun broadcast(intent: Intent) {
        LocalBroadcastManager.getInstance(this).sendBroadcast(intent)
    }

    // -------------------------------------------------------- notification

    private fun createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        // IMPORTANCE_LOW: the notification is a progress readout that Android
        // obliges a foreground service to show, not an alert the user asked
        // for - so it must never make a sound or heads-up.
        val channel = NotificationChannel(
            CHANNEL_ID, "下载", NotificationManager.IMPORTANCE_LOW
        ).apply { description = "下载进行中的常驻通知" }
        // Null-safe on purpose: createChannel runs before startForeground, so
        // a throw here would kill the service before it ever reaches the
        // foreground deadline. Losing the channel only costs the notification.
        getSystemService(NotificationManager::class.java)
            ?.createNotificationChannel(channel)
    }

    private fun buildNotification(): Notification {
        val open = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, CHANNEL_ID)
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        val stop = PendingIntent.getService(
            this,
            1,
            Intent(this, DownloadService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return builder
            .addAction(
                Notification.Action.Builder(
                    null as android.graphics.drawable.Icon?, "停止", stop
                ).build()
            )
            .setContentTitle("Telegram 媒体下载")
            .setContentText(notificationText)
            .setSmallIcon(android.R.drawable.stat_sys_download)
            .setContentIntent(open)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .build()
    }

    private fun goForeground() {
        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID, notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun updateNotification() {
        // Same reasoning as createChannel: this runs from the poll loop,
        // outside any try, and a missed notification update must never take
        // the service down with it.
        getSystemService(NotificationManager::class.java)
            ?.notify(NOTIFICATION_ID, buildNotification())
    }

    // ------------------------------------------------------------ progress

    private fun scheduleProgressPoll() {
        worker.postDelayed({
            val text = readProgress()
            if (text != null && text != notificationText) {
                notificationText = text
                updateNotification()
            }
            scheduleProgressPoll()
        }, 2000)
    }

    /**
     * Summarise the in-flight download for the notification, or null to keep
     * the current text.
     *
     * The stats live in a dict the asyncio download thread mutates, so a read
     * can land mid-mutation and raise; the previous text is kept in that case
     * rather than showing a blank or stale-looking notification.
     */
    private fun readProgress(): String? {
        return try {
            val results = Python.getInstance()
                .getModule("module.download_stat")
                .callAttr("get_download_result")
            var done = 0
            var total = 0
            var active: String? = null
            for (messages in results.asMap().values) {
                for (record in messages.asMap().values) {
                    // dict.get() rather than asMap()[...]: the Java map
                    // returned by asMap is keyed by PyObject, so a lookup
                    // would depend on PyObject hashing matching Python's.
                    val downloaded = record.callAttr("get", "down_byte")?.toLong() ?: 0L
                    val size = record.callAttr("get", "total_size")?.toLong() ?: 0L
                    total++
                    if (size > 0 && downloaded >= size) {
                        done++
                    } else if (active == null) {
                        val name = File(
                            record.callAttr("get", "file_name")?.toString() ?: ""
                        ).name
                        val percent = if (size > 0) downloaded * 100 / size else 0
                        active = "$name $percent%"
                    }
                }
            }
            when {
                total == 0 -> "等待下载任务"
                active != null -> "正在下载 $active（已完成 $done/$total）"
                else -> "已完成 $done/$total"
            }
        } catch (t: Throwable) {
            Log.d(TAG, "progress read skipped: $t")
            null
        }
    }
}
