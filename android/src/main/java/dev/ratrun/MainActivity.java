// SPDX-License-Identifier: AGPL-3.0-only
package dev.ratrun;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.webkit.CookieManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Finds your Ratrun server, then shows its screens. */
public class MainActivity extends Activity {
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private SharedPreferences prefs;
    private WebView web;
    private boolean failed;
    private int search;            // a newer search makes older results stale

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("ratrun", MODE_PRIVATE);
        String server = prefs.getString("server", null);
        if (server == null) showConnect(null);
        else showWeb(server);
    }

    // ---------------------------------------------------------------- choosing a server

    private void showConnect(String problem) {
        closeWeb();
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(28), dp(20), dp(28));
        box.addView(text("Ratrun", 26, R.color.text, true));
        if (problem != null) box.addView(text(problem, 16, R.color.text, false));

        final TextView status = text("", 16, R.color.soft, false);
        final LinearLayout found = new LinearLayout(this);
        found.setOrientation(LinearLayout.VERTICAL);
        final Button again = button("Search again", false);
        box.addView(status);
        box.addView(found);
        box.addView(again);

        box.addView(text("Or type the address", 16, R.color.text, true));
        final EditText address = new EditText(this);
        address.setHint("192.168.1.20");
        address.setContentDescription("Server address");
        address.setSingleLine();
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setImeOptions(EditorInfo.IME_ACTION_GO);
        address.setText(prefs.getString("server", ""));
        box.addView(address);
        final Button connect = button("Connect", true);
        box.addView(connect);
        box.addView(text("No server yet? The command to install one is on ratrun's GitHub page. "
                + "Away from home, use its Tailscale address.", 14, R.color.soft, false));

        final Runnable go = () -> {
            final String url = Finder.clean(address.getText().toString());
            if (url == null) {
                status.setText("That doesn't look like an address.");
                return;
            }
            search++;
            final int mine = search;
            connect.setEnabled(false);
            status.setText("Connecting…");
            io.execute(() -> {
                final boolean ok = Finder.isRatrun(url, 6000);
                runOnUiThread(() -> {
                    if (isDestroyed() || mine != search) return;
                    connect.setEnabled(true);
                    if (ok) use(url);
                    else status.setText("Ratrun didn't answer at " + url + ".");
                });
            });
        };
        connect.setOnClickListener(v -> go.run());
        address.setOnEditorActionListener((v, id, e) -> {
            go.run();
            return true;
        });

        final Runnable look = () -> {
            search++;
            final int mine = search;
            found.removeAllViews();
            again.setVisibility(View.GONE);
            status.setText("Looking for Ratrun on your Wi-Fi…");
            io.execute(() -> {
                final java.util.List<String> hits = Finder.search(this);
                runOnUiThread(() -> {
                    if (isDestroyed() || mine != search) return;
                    again.setVisibility(View.VISIBLE);
                    status.setText(hits.isEmpty() ? "Couldn't find Ratrun on this Wi-Fi." : "Found it. Tap to connect.");
                    for (final String url : hits) {
                        Button b = button(url.replace("http://", ""), true);
                        b.setOnClickListener(v -> use(url));
                        found.addView(b);
                    }
                });
            });
        };
        again.setOnClickListener(v -> look.run());

        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.addView(box);
        setContentView(scroll);
        look.run();
    }

    private void use(String url) {
        search++;
        prefs.edit().putString("server", url).apply();
        showWeb(url);
    }

    // ---------------------------------------------------------------- the screens

    @SuppressLint("SetJavaScriptEnabled")   // only ever loads the user's own server
    private void showWeb(final String server) {
        closeWeb();
        failed = false;
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.bg));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        web.setWebChromeClient(new WebChromeClient());      // needed for confirm boxes
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                if (Finder.sameServer(server, u)) return false;
                if ("https".equals(u.getScheme())) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, u).addCategory(Intent.CATEGORY_BROWSABLE));
                    } catch (ActivityNotFoundException ignored) {
                        // no browser installed
                    }
                }
                return true;
            }

            @Override
            public void onPageStarted(WebView v, String url, Bitmap icon) {
                failed = false;
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame() && !failed) {
                    failed = true;
                    showOffline(server);
                }
            }
        });
        FrameLayout frame = new FrameLayout(this);
        frame.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(frame);
        web.loadUrl(server + "/");
    }

    private void showOffline(final String server) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER_VERTICAL);
        box.setPadding(dp(20), dp(28), dp(20), dp(28));
        box.addView(text("Can't reach Ratrun", 22, R.color.text, true));
        box.addView(text("Your builds carry on without your phone. Check you're on the same Wi-Fi as "
                + server.replaceFirst("https?://", "") + ", or that Tailscale is on.", 16, R.color.soft, false));
        Button retry = button("Try again", true);
        retry.setOnClickListener(v -> showWeb(server));
        box.addView(retry);
        Button other = button("Find it again", false);
        other.setOnClickListener(v -> showConnect(null));
        box.addView(other);
        closeWeb();
        setContentView(box);
    }

    private void closeWeb() {
        if (web == null) return;
        final WebView old = web;
        web = null;
        if (old.getParent() != null) ((ViewGroup) old.getParent()).removeView(old);
        // Not straight away: this can run inside one of its own callbacks.
        old.post(old::destroy);
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (web == null) {
            super.onBackPressed();
            return;
        }
        web.evaluateJavascript("!!(window.ratrunBack && ratrunBack())", handled -> {
            if (!"true".equals(handled) && !isFinishing()) finish();
        });
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (web != null) web.onPause();
        CookieManager.getInstance().flush();       // stay signed in if Android stops the app
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
    }

    @Override
    protected void onDestroy() {
        closeWeb();
        io.shutdownNow();
        super.onDestroy();
    }

    // ---------------------------------------------------------------- small helpers

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private TextView text(String s, int size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(size);
        t.setTextColor(getColor(color));
        if (bold) t.setTypeface(t.getTypeface(), android.graphics.Typeface.BOLD);
        t.setPadding(0, dp(10), 0, dp(6));
        return t;
    }

    private Button button(String s, boolean main) {
        Button b = new Button(this);
        b.setText(s);
        b.setAllCaps(false);
        b.setTextSize(16);
        b.setTextColor(getColor(main ? R.color.on_accent : R.color.text));
        GradientDrawable g = new GradientDrawable();
        g.setCornerRadius(dp(8));
        g.setColor(getColor(main ? R.color.accent : R.color.card));
        if (!main) g.setStroke(dp(1), getColor(R.color.line));
        b.setBackground(new android.graphics.drawable.RippleDrawable(
                android.content.res.ColorStateList.valueOf(0x33808080), g, null));
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(50));
        p.topMargin = dp(10);
        b.setLayoutParams(p);
        return b;
    }
}
