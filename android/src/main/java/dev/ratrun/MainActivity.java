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
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.ByteArrayInputStream;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Shows Ratrun's screens: from this phone by default, or from a server if one was chosen. */
public class MainActivity extends Activity {
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    /** Made-up address for the screens inside the app. Nothing is ever fetched from it. */
    private static final String INSIDE = "https://inside.ratrun.invalid";
    private static final String CSP = "default-src 'self'; frame-src 'none'; base-uri 'none'; form-action 'self'";
    private final ExecutorService calls = Executors.newFixedThreadPool(4);
    private boolean visible;
    private SharedPreferences prefs;
    private WebView web;
    private boolean failed;
    private int search;            // a newer search makes older results stale

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("ratrun", MODE_PRIVATE);
        String server = prefs.getString("server", null);
        if (server == null) showLocal();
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

        Button none = button("Run on this phone, no server", false);
        none.setOnClickListener(v -> {
            search++;
            prefs.edit().remove("server").apply();
            showLocal();
        });
        box.addView(none);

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
        box.addView(text("You don't need a server. One only helps if you want pushes noticed within a minute. "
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
        Local.schedule(this, false);        // the server does the work now
        wake(false);
        showWeb(url);
    }

    // ---------------------------------------------------------------- the screens

    @SuppressLint("SetJavaScriptEnabled")   // only ever loads the user's own server
    private void showWeb(final String server) {
        final boolean inside = server.equals(INSIDE);
        closeWeb();
        failed = false;
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.bg));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setUserAgentString(s.getUserAgentString() + " RatrunApp");
        // Only our own screens get to call into the app, never a page from a server.
        if (inside) web.addJavascriptInterface(new Bridge(), "RatrunPhone");
        web.setWebChromeClient(new WebChromeClient());      // needed for confirm boxes
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                if (inside ? INSIDE.equals(u.getScheme() + "://" + u.getHost()) : Finder.sameServer(server, u)) return false;
                if (!inside && "ratrun".equals(u.getScheme()) && r.hasGesture()) {
                    v.post(() -> showConnect(null));
                    return true;
                }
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
            public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                if (!inside) return null;
                String path = r.getUrl().getPath();
                String name = "/".equals(path) ? "index.html" : "/static/app.js".equals(path) ? "app.js"
                        : "/static/app.css".equals(path) ? "app.css" : null;
                Map<String, String> headers = new HashMap<>();
                headers.put("Content-Security-Policy", CSP);
                try {
                    if (name != null && INSIDE.equals(r.getUrl().getScheme() + "://" + r.getUrl().getHost())) {
                        String type = name.endsWith("js") ? "text/javascript" : name.endsWith("css") ? "text/css" : "text/html";
                        return new WebResourceResponse(type, "utf-8", 200, "OK", headers,
                                new ByteArrayInputStream(Local.asset(MainActivity.this, name)));
                    }
                } catch (java.io.IOException ignored) {
                    // answered below
                }
                return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", headers,
                        new ByteArrayInputStream(new byte[0]));
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                CookieManager.getInstance().flush();       // remember a sign-in straight away
            }

            @Override
            public void onPageStarted(WebView v, String url, Bitmap icon) {
                failed = false;
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame() && !failed && !inside) {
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

    private void showLocal() {
        Local.schedule(this, true);
        wake(true);
        showWeb(INSIDE);
    }

    /** Tells Ratrun whether to check every few seconds (on screen) or leave it to Background. */
    private void wake(final boolean on) {
        final boolean want = on && visible && prefs.getString("server", null) == null;
        io.execute(() -> {
            try {
                if (want || Local.running()) Local.get(this).callAttr("awake", want);
            } catch (Exception e) {
                android.util.Log.e("Ratrun", "couldn't start", e);
            }
        });
    }

    /** What the screens can ask the app to do. */
    private final class Bridge {
        @JavascriptInterface
        public void call(final int id, String method, String path, String query, String body) {
            final WebView from = web;
            calls.execute(() -> {
                String reply;
                try {
                    reply = Local.get(MainActivity.this).callAttr("handle", method, path, query, body).toString();
                } catch (Exception e) {
                    android.util.Log.e("Ratrun", "call failed", e);
                    reply = "{\"status\":500,\"body\":{\"detail\":\"Ratrun couldn't start on this phone\"}}";
                }
                final String js = "ratrunReply(" + id + "," + reply + ")";     // Python escapes it to plain ASCII JSON
                runOnUiThread(() -> {
                    if (web != null && web == from) web.evaluateJavascript(js, null);
                });
            });
        }

        @JavascriptInterface
        public void askNotify() {
            if (android.os.Build.VERSION.SDK_INT >= 33) runOnUiThread(() ->
                    requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS}, 1));
        }

        @JavascriptInterface
        public void battery() {
            runOnUiThread(() -> startActivity(new Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.fromParts("package", getPackageName(), null))));
        }

        @JavascriptInterface
        public void server() {
            runOnUiThread(() -> showConnect(null));
        }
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
        Button none = button("Run on this phone instead", false);
        none.setOnClickListener(v -> {
            prefs.edit().remove("server").apply();
            showLocal();
        });
        box.addView(none);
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
            if (prefs.getString("server", null) == null) showLocal();
            else super.onBackPressed();
            return;
        }
        web.evaluateJavascript("!!(window.ratrunBack && ratrunBack())", handled -> {
            if (!"true".equals(handled) && !isFinishing()) finish();
        });
    }

    @Override
    protected void onPause() {
        super.onPause();
        visible = false;
        wake(false);
        if (web != null) web.onPause();
        CookieManager.getInstance().flush();       // stay signed in if Android stops the app
    }

    @Override
    protected void onResume() {
        super.onResume();
        visible = true;
        wake(true);
        if (web != null) web.onResume();
    }

    @Override
    protected void onDestroy() {
        closeWeb();
        io.shutdown();             // let the last "asleep" message through
        calls.shutdown();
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
