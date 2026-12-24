// SPDX-License-Identifier: AGPL-3.0-only
package dev.ratrun;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.Uri;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/** Finds Ratrun by asking each address on the phone's own network. */
final class Finder {
    static final int PORT = 8700;

    private Finder() {}

    static List<String> search(Context c) {
        Set<String> hosts = new LinkedHashSet<>();
        ConnectivityManager cm = c.getSystemService(ConnectivityManager.class);
        for (Network n : cm.getAllNetworks()) {
            LinkProperties lp = cm.getLinkProperties(n);
            if (lp == null) continue;
            for (LinkAddress la : lp.getLinkAddresses()) {
                if (!(la.getAddress() instanceof Inet4Address) || !la.getAddress().isSiteLocalAddress()) continue;
                byte[] a = la.getAddress().getAddress();
                String net = (a[0] & 255) + "." + (a[1] & 255) + "." + (a[2] & 255) + ".";
                for (int i = 1; i < 255; i++) if (i != (a[3] & 255)) hosts.add(net + i);
            }
        }
        final List<String> hits = Collections.synchronizedList(new ArrayList<>());
        ExecutorService pool = Executors.newFixedThreadPool(48);
        for (final String h : hosts) {
            pool.execute(() -> {
                try (Socket s = new Socket()) {
                    s.connect(new InetSocketAddress(h, PORT), 900);
                } catch (Exception e) {
                    return;
                }
                String url = "http://" + h + ":" + PORT;
                if (isRatrun(url, 3000)) hits.add(url);
            });
        }
        pool.shutdown();
        try {
            pool.awaitTermination(25, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
        pool.shutdownNow();
        return new ArrayList<>(hits);
    }

    static boolean isRatrun(String url, int timeout) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(url + "/hello").openConnection();
            c.setConnectTimeout(timeout);
            c.setReadTimeout(timeout);
            c.setInstanceFollowRedirects(false);
            if (c.getResponseCode() != 200) return false;
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] b = new byte[512];
                int n;
                while (out.size() < 2048 && (n = in.read(b)) > 0) out.write(b, 0, n);
            }
            return new JSONObject(out.toString("UTF-8")).has("ratrun");
        } catch (Exception e) {
            return false;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    /** "192.168.1.20" becomes "http://192.168.1.20:8700". Null if it isn't an address. */
    static String clean(String typed) {
        String s = typed.trim();
        if (s.isEmpty()) return null;
        boolean scheme = s.matches("(?i)https?://.*");
        Uri u = Uri.parse(scheme ? s : "http://" + s);
        String host = u.getHost();
        if (host == null || !host.matches("[A-Za-z0-9.-]+")) return null;
        String sch = u.getScheme().toLowerCase();
        int port = u.getPort() > 0 ? u.getPort() : sch.equals("https") ? 443 : PORT;
        return sch + "://" + host.toLowerCase() + (sch.equals("https") && port == 443 ? "" : ":" + port);
    }

    static boolean sameServer(String server, Uri u) {
        return u.getHost() != null && server.equals(clean(u.toString()));
    }
}
