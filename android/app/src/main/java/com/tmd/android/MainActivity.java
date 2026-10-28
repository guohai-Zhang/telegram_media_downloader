package com.tmd.android;

import android.app.Activity;
import android.os.Bundle;
import android.util.Log;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

/**
 * Dependency-verification harness: starts the Python runtime and writes the
 * probe's report to logcat under the PROBE tag, one line per dependency.
 */
public class MainActivity extends Activity {

    private static final String TAG = "PROBE";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }

        try {
            PyObject report = Python.getInstance()
                    .getModule("probe_deps")
                    .callAttr("run");
            for (String line : report.toString().split("\n")) {
                Log.i(TAG, line);
            }
        } catch (Throwable t) {
            Log.i(TAG, "PROBE CRASHED: " + t);
        }
    }
}
