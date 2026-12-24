// SPDX-License-Identifier: AGPL-3.0-only
package dev.ratrun;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.job.JobInfo;
import android.app.job.JobScheduler;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;

/** Ratrun itself (server/phone.py), running inside the app. Never call these on the main thread. */
final class Local {
    static final int JOBS = 1, RULES = 2;
    private static PyObject ratrun;

    private Local() {}

    static synchronized PyObject get(Context any) throws Exception {
        if (ratrun == null) {
            Context c = any.getApplicationContext();
            if (!Python.isStarted()) Python.start(new AndroidPlatform(c));
            JSONObject files = new JSONObject();
            for (String n : new String[]{"ratrun.yml", "circleci.yml"}) {
                files.put(n, new String(asset(c, n), "UTF-8"));
            }
            PyObject m = Python.getInstance().getModule("phone");
            m.callAttr("start", c.getFilesDir().getPath(), files.toString(), new Alerts(c));
            ratrun = m;
        }
        return ratrun;
    }

    static synchronized boolean running() {
        return ratrun != null;
    }

    static byte[] asset(Context c, String name) throws IOException {
        try (InputStream in = c.getAssets().open(name)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] b = new byte[8192];
            int n;
            while ((n = in.read(b)) > 0) out.write(b, 0, n);
            return out.toByteArray();
        }
    }

    /** Android runs these while the app is closed. 15 minutes is the shortest it allows. */
    static void schedule(Context c, boolean on) {
        JobScheduler js = c.getSystemService(JobScheduler.class);
        if (!on) {
            js.cancelAll();
            return;
        }
        ComponentName me = new ComponentName(c, Background.class);
        if (js.getPendingJob(JOBS) == null) {
            js.schedule(new JobInfo.Builder(JOBS, me).setPeriodic(15 * 60_000L).setPersisted(true)
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).build());
        }
        if (js.getPendingJob(RULES) == null) {
            js.schedule(new JobInfo.Builder(RULES, me).setPeriodic(12 * 3600_000L).setPersisted(true)
                    .setRequiredNetworkType(JobInfo.NETWORK_TYPE_UNMETERED).setRequiresBatteryNotLow(true).build());
        }
    }

    /** Python calls alert() when a job fails or a provider changes something. */
    public static final class Alerts {
        private final Context c;

        Alerts(Context c) {
            this.c = c;
        }

        public void alert(String title, String body) {
            NotificationManager nm = c.getSystemService(NotificationManager.class);
            nm.createNotificationChannel(new NotificationChannel("alerts", "Failed jobs and rule changes",
                    NotificationManager.IMPORTANCE_DEFAULT));
            PendingIntent open = PendingIntent.getActivity(c, 0, new Intent(c, MainActivity.class),
                    PendingIntent.FLAG_IMMUTABLE);
            nm.notify(title.hashCode(), new Notification.Builder(c, "alerts")
                    .setSmallIcon(R.drawable.ic_alert).setContentTitle(title).setContentText(body)
                    .setStyle(new Notification.BigTextStyle().bigText(body))
                    .setContentIntent(open).setAutoCancel(true).build());
        }
    }
}
