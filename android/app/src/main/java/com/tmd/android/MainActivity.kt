package com.tmd.android

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.webkit.CookieManager
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.localbroadcastmanager.content.LocalBroadcastManager
import com.chaquo.python.Python

/**
 * The whole user interface: a WebView onto the Flask server the service hosts.
 *
 * There is no second set of templates. The pages rendered here are the same
 * `module/templates` HTML the macOS app shows, served by the same Flask
 * app, so the Android screen is the desktop screen. Anything Android-only -
 * the notification permission prompt, the interrupted-download notice - is a
 * native dialog outside the WebView, so the shared templates stay unforked.
 *
 * The Activity owns nothing that downloads depend on: it may be destroyed by
 * a swipe or by memory pressure at any moment and the service carries on.
 */
class MainActivity : Activity() {

    companion object {
        private const val TAG = "MainActivity"
    }

    private var webView: WebView? = null

    /** Guards against loading twice when the broadcast races the static endpoint. */
    private var loaded = false

    /**
     * onCreate can bail out before registering (revoked permission), and
     * unregistering a receiver that was never registered throws.
     */
    private var registered = false

    private val endpointReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            val error = intent.getStringExtra(DownloadService.EXTRA_ERROR)
            if (error != null) {
                Log.e(TAG, "service failed to boot: $error")
                // Reset the guard: a failed boot is retried on the next
                // launch (DownloadService clears its own `booting` flag in
                // the same failure path), and without this the Activity would
                // ignore the endpoint that retry eventually broadcasts and
                // keep showing a blank WebView for the life of the install.
                loaded = false
                showMessage("下载服务启动失败", error)
                return
            }
            val port = intent.getIntExtra(DownloadService.EXTRA_PORT, -1)
            val token = intent.getStringExtra(DownloadService.EXTRA_TOKEN)
            // The token is never logged. logcat is readable over adb on a
            // debuggable build and is copied verbatim into bug reports, and
            // the token is what stands between another installed app and the
            // download list.
            Log.i(TAG, "endpoint port=$port token=" + if (token == null) "missing" else "received")
            if (token != null && port > 0) {
                load(DownloadService.Endpoint(port, token))
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // Storage is re-checked on every entry into this screen, not only on
        // the one through onboarding: the service's notification PendingIntent
        // opens MainActivity directly, so this is a third entry route that
        // onboarding's gate never sees. The checks must therefore be the same
        // pair onboarding applies - the permission AND an actual write probe -
        // or a user arriving from the notification with the permission held
        // and the volume unmounted would reach the WebView and start the
        // service against an unwritable save_path: exactly the silent download
        // failure the gate exists to prevent.
        //
        // This covers entry, not the whole lifetime: a revocation while this
        // Activity is already foregrounded is not noticed here. In practice
        // toggling the appop restarts the process, which brings us back
        // through onCreate.
        if (!StorageBridge.hasAllFilesAccess(this) ||
            StorageBridge.saveRootProblem() != null
        ) {
            startActivity(Intent(this, OnboardingActivity::class.java))
            finish()
            return
        }

        webView = WebView(this).also {
            setContentView(it)
            configure(it)
        }

        // Registered before the service is started, so the broadcast cannot be
        // missed on a cold launch. LocalBroadcastManager is in-process only:
        // the token never becomes readable by another app.
        LocalBroadcastManager.getInstance(this).registerReceiver(
            endpointReceiver, IntentFilter(DownloadService.ACTION_ENDPOINT)
        )
        registered = true

        // API 33+ keeps the ongoing notification hidden without this. The
        // service runs either way; only its notification would be invisible.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
            != PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }

        DownloadService.start(this)

        // The service may already have booted during an earlier Activity
        // lifetime, in which case its broadcast is long gone.
        DownloadService.endpoint?.let { load(it) }
    }

    override fun onDestroy() {
        if (registered) {
            LocalBroadcastManager.getInstance(this).unregisterReceiver(endpointReceiver)
            registered = false
        }
        // Detached from the view tree first: destroying an attached WebView
        // throws on some OEM builds.
        webView?.let {
            setContentView(android.view.View(this))
            it.destroy()
        }
        webView = null
        super.onDestroy()
    }

    /** In-page back navigation before leaving the app, as a browser would. */
    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        val view = webView
        if (view != null && view.canGoBack()) {
            view.goBack()
        } else {
            super.onBackPressed()
        }
    }

    // ------------------------------------------------------------ webview

    private fun configure(view: WebView) {
        // JavaScript and DOM storage match what pywebview gives the desktop
        // window; the GUI script is built on both.
        view.settings.javaScriptEnabled = true
        view.settings.domStorageEnabled = true

        // The token travels on the cookie the first navigation plants (see
        // module/web.py), so cookies are not optional here.
        CookieManager.getInstance().setAcceptCookie(true)

        // Keeps every navigation inside this WebView rather than handing an
        // http://127.0.0.1 URL - token and all - to an external browser.
        view.webViewClient = WebViewClient()
    }

    /**
     * Point the WebView at the local server.
     *
     * The URL shape is the desktop one (`gui_main.py`): the token rides in
     * the query string of the first navigation. The server answers it with a
     * HttpOnly cookie, and every request the browser issues afterwards -
     * in-page navigations, redirects, the layui CSS/JS/font subresources, the
     * jQuery XHRs - carries that cookie automatically. The page script also
     * reads the same `?token=` out of the location and sends it as the
     * X-Token header, which is what the api routes and the POSTs require; the cookie
     * is deliberately not enough for those.
     *
     * The one request class a cookie cannot cover is anything issued from a
     * different origin or a separate browsing context - a `target=_blank`
     * window or an iframe to another host. The shared templates have neither.
     */
    private fun load(endpoint: DownloadService.Endpoint) {
        if (loaded) return
        loaded = true
        webView?.loadUrl("http://127.0.0.1:${endpoint.port}/?token=${endpoint.token}")
        showInterruptedNotice()
    }

    // ------------------------------------------------------------- notice

    /**
     * Surface `android_main.interrupted_notice()` natively, if there is one.
     *
     * A native dialog rather than markup injected into the page: the whole
     * point of this shell is that the HTML stays identical to the desktop's.
     * It is a dialog and not a Snackbar only to avoid pulling in the Material
     * components library and its theme requirements for a single one-off
     * message.
     */
    private fun showInterruptedNotice() {
        val notice = try {
            Python.getInstance().getModule("android_main")
                .callAttr("interrupted_notice")?.toString()
        } catch (t: Throwable) {
            Log.w(TAG, "interrupted notice unavailable: $t")
            null
        }
        if (!notice.isNullOrEmpty()) {
            showMessage("提示", notice)
        }
    }

    private fun showMessage(title: String, message: String) {
        if (isFinishing) return
        AlertDialog.Builder(this)
            .setTitle(title)
            .setMessage(message)
            .setPositiveButton(android.R.string.ok, null)
            .show()
    }
}
