package com.tmd.android;

import android.Manifest;
import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.util.Log;

import androidx.localbroadcastmanager.content.LocalBroadcastManager;

/**
 * Launcher Activity.
 *
 * For now it only starts the foreground service and reports the endpoint the
 * service broadcasts back. Task 7 replaces the body with the WebView that
 * loads http://127.0.0.1:&lt;port&gt;?token=&lt;token&gt;.
 *
 * The Activity is deliberately thin: it may be destroyed at any moment - by a
 * swipe, by a rotation, by memory pressure - and nothing that keeps downloads
 * running may live here.
 */
public class MainActivity extends Activity {

    private static final String TAG = "MainActivity";

    private final BroadcastReceiver endpointReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            String error = intent.getStringExtra(DownloadService.EXTRA_ERROR);
            if (error != null) {
                Log.e(TAG, "service failed to boot: " + error);
                return;
            }
            // The token is deliberately NOT logged. Until Task 7 tightens the
            // request guard, it is the only thing protecting the server, and
            // logcat is captured verbatim by bug reports and readable over adb
            // on a debuggable build. The port alone proves the hand-off worked.
            Log.i(TAG, "endpoint port=" + intent.getIntExtra(DownloadService.EXTRA_PORT, -1)
                    + " token=" + (intent.getStringExtra(DownloadService.EXTRA_TOKEN) == null
                            ? "missing" : "received"));
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // Registered before the service is started, so the broadcast cannot be
        // missed on a cold launch. LocalBroadcastManager is in-process only:
        // the token never becomes readable by another app.
        LocalBroadcastManager.getInstance(this).registerReceiver(
                endpointReceiver, new IntentFilter(DownloadService.ACTION_ENDPOINT));

        // API 33+ keeps the ongoing notification hidden without this. The
        // service runs either way; only its notification would be invisible.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                        != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }

        DownloadService.start(this, DownloadService.defaultOverrides(this));

        // The service may already have booted during an earlier Activity
        // lifetime, in which case its broadcast is long gone.
        DownloadService.Endpoint ready = DownloadService.getEndpoint();
        if (ready != null) {
            Log.i(TAG, "endpoint already up port=" + ready.getPort());
        }
    }

    @Override
    protected void onDestroy() {
        LocalBroadcastManager.getInstance(this).unregisterReceiver(endpointReceiver);
        super.onDestroy();
    }
}
