// SPDX-License-Identifier: AGPL-3.0-only
package dev.ratrun;

import android.app.job.JobParameters;
import android.app.job.JobService;
import android.util.Log;

/** Checks for pushes, starts and follows builds, and reads the providers' rules while the app is closed. */
public class Background extends JobService {
    @Override
    public boolean onStartJob(final JobParameters p) {
        new Thread(() -> {
            try {
                Local.get(this).callAttr("background", p.getJobId() == Local.RULES);
            } catch (Exception e) {
                Log.e("Ratrun", "background check failed", e);
            } finally {
                jobFinished(p, false);
            }
        }).start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters p) {
        return false;          // it runs again next time anyway
    }
}
