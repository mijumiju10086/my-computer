package com.pivotlink.tablet;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Direct Phone-to-Tablet Trackpad Receiver (Zero PC, Zero Cloud, Zero Audio).
 * Connects directly to HarmonyOS LinkServer (HTTP 19810 /api/pair + TCP 19813 + UDP fast-path)
 * and routes pointer/scroll/click commands to TabletCursorService.
 */
public class TabletPointerReceiver {
    public interface StatusListener {
        void onStatusChanged(String statusJson);
    }

    private static final String PREF_NAME = "mc_phone_touchpad";
    private static final String KEY_HOST = "phone_host";
    private static final String KEY_TOKEN = "phone_token";
    private static final String KEY_NAME = "phone_name";
    private static final String KEY_NATURAL_SCROLL = "natural_scroll";
    private static final String KEY_CURSOR_SPEED = "cursor_speed";
    private static final String KEY_TLS_PORT = "phone_tls_port";
    private static final String KEY_TLS_SHA256 = "phone_tls_sha256";
    private static final String KEY_TLS_LOCKED = "phone_tls_locked";

    private static final int PHONE_HTTP_PORT = 19810;
    private static final int PHONE_CTRL_PORT = 19813;
    private static final int PHONE_TLS_HTTP_PORT = 19815;
    private static final int PHONE_TLS_CTRL_PORT = 19816;

    private static volatile TabletPointerReceiver sInstance = null;

    private final Context appCtx;
    private final SharedPreferences prefs;
    private volatile StatusListener listener;
    private final AtomicBoolean pairingBusy = new AtomicBoolean(false);

    private volatile boolean wantRunning = false;
    private volatile boolean connected = false;
    private volatile String transport = "offline";
    private volatile String lastError = "";
    private volatile String activeHost = "";
    private volatile String activeName = "";
    private volatile Socket activeTcpSock = null;
    private volatile DatagramSocket activeUdpSock = null;
    private volatile Thread workerThread = null;
    private volatile int connGen = 0;

    public static TabletPointerReceiver getOrCreate(Context ctx) {
        TabletPointerReceiver inst = sInstance;
        if (inst == null) {
            synchronized (TabletPointerReceiver.class) {
                inst = sInstance;
                if (inst == null) {
                    inst = new TabletPointerReceiver(ctx, null);
                    sInstance = inst;
                }
            }
        }
        return inst;
    }

    public static TabletPointerReceiver getInstanceOrNull() {
        return sInstance;
    }

    public void setStatusListener(StatusListener listener) {
        this.listener = listener;
    }

    public void clearStatusListener(StatusListener expected) {
        if (this.listener == expected) {
            this.listener = null;
        }
    }

    public TabletPointerReceiver(Context ctx, StatusListener listener) {
        this.appCtx = ctx.getApplicationContext();
        this.prefs = appCtx.getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE);
        this.listener = listener;
        this.activeHost = prefs.getString(KEY_HOST, "");
        this.activeName = prefs.getString(KEY_NAME, "");
    }

    public String getStatusJson() {
        JSONObject o = new JSONObject();
        try {
            String savedHost = prefs.getString(KEY_HOST, "");
            String savedTok = prefs.getString(KEY_TOKEN, "");
            String savedName = prefs.getString(KEY_NAME, "");
            o.put("connected", connected);
            o.put("running", wantRunning);
            o.put("pairing", pairingBusy.get());
            o.put("transport", transport);
            o.put("host", activeHost.isEmpty() ? savedHost : activeHost);
            o.put("deviceName", activeName.isEmpty() ? savedName : activeName);
            o.put("paired", !savedTok.isEmpty());
            o.put("serviceEnabled", TabletCursorService.isRunning());
            o.put("error", lastError == null ? "" : lastError);
            o.put("gatewayHint", savedHost.isEmpty() ? "192.168.43.1" : savedHost);
            o.put("naturalScroll", prefs.getBoolean(KEY_NATURAL_SCROLL, true));
            o.put("cursorSpeed", (double) Math.round(prefs.getFloat(KEY_CURSOR_SPEED, 1.35f) * 100f) / 100.0);
        } catch (Exception ignored) {
        }
        return o.toString();
    }

    public String updateInputPrefs(boolean naturalScroll, float cursorSpeed) {
        float clamped = Math.max(0.6f, Math.min(2.5f, cursorSpeed));
        prefs.edit()
                .putBoolean(KEY_NATURAL_SCROLL, naturalScroll)
                .putFloat(KEY_CURSOR_SPEED, clamped)
                .apply();
        TabletCursorService svc = TabletCursorService.getInstance();
        if (svc != null) {
            svc.updateInputPrefs(naturalScroll, clamped);
        }
        emitStatus();
        return getStatusJson();
    }

    private HttpURLConnection openPhoneHttpConnection(String host, String path) throws Exception {
        int tlsPort = prefs.getInt(KEY_TLS_PORT, 0);
        String pinnedSha = prefs.getString(KEY_TLS_SHA256, "").trim().toLowerCase(Locale.US);
        boolean tlsLocked = prefs.getBoolean(KEY_TLS_LOCKED, false);
        if (tlsPort > 0 && pinnedSha.length() == 64) {
            URL tlsUrl = new URL("https://" + host + ":" + tlsPort + path);
            javax.net.ssl.HttpsURLConnection https = (javax.net.ssl.HttpsURLConnection) tlsUrl.openConnection(Proxy.NO_PROXY);
            https.setSSLSocketFactory(buildPinnedSocketFactory(pinnedSha));
            https.setHostnameVerifier((h, s) -> host.equals(h));
            return https;
        }
        if (tlsLocked) {
            throw new SecurityException("TLS downgraded or fingerprint missing");
        }
        URL url = new URL("http://" + host + ":" + PHONE_HTTP_PORT + path);
        return (HttpURLConnection) url.openConnection(Proxy.NO_PROXY);
    }

    private HttpURLConnection openPairHttpConnection(String host, String path) throws Exception {
        // Explicit 6-digit PIN pairing must not rely on or erase existing session TLS pin before success.
        URL url = new URL("http://" + host + ":" + PHONE_HTTP_PORT + path);
        return (HttpURLConnection) url.openConnection(Proxy.NO_PROXY);
    }

    private javax.net.ssl.SSLSocketFactory buildPinnedSocketFactory(final String expectedSha256Hex) throws Exception {
        final javax.net.ssl.TrustManager[] trustManagers = new javax.net.ssl.TrustManager[]{
                new javax.net.ssl.X509TrustManager() {
                    @Override
                    public java.security.cert.X509Certificate[] getAcceptedIssuers() {
                        return new java.security.cert.X509Certificate[0];
                    }

                    @Override
                    public void checkClientTrusted(java.security.cert.X509Certificate[] chain, String authType) {
                    }

                    @Override
                    public void checkServerTrusted(java.security.cert.X509Certificate[] chain, String authType)
                            throws java.security.cert.CertificateException {
                        if (chain == null || chain.length == 0) {
                            throw new java.security.cert.CertificateException("Empty certificate chain");
                        }
                        try {
                            MessageDigest md = MessageDigest.getInstance("SHA-256");
                            byte[] digest = md.digest(chain[0].getEncoded());
                            StringBuilder sb = new StringBuilder(digest.length * 2);
                            for (byte b : digest) {
                                sb.append(String.format(Locale.US, "%02x", b));
                            }
                            if (!MessageDigest.isEqual(
                                    sb.toString().getBytes(StandardCharsets.US_ASCII),
                                    expectedSha256Hex.getBytes(StandardCharsets.US_ASCII))) {
                                throw new java.security.cert.CertificateException("TLS fingerprint mismatch");
                            }
                        } catch (java.security.cert.CertificateException ce) {
                            throw ce;
                        } catch (Exception e) {
                            throw new java.security.cert.CertificateException("Fingerprint check failed", e);
                        }
                    }
                }
        };
        javax.net.ssl.SSLContext ctx = javax.net.ssl.SSLContext.getInstance("TLS");
        ctx.init(null, trustManagers, new SecureRandom());
        return ctx.getSocketFactory();
    }

    public String pullPhoneClipboard() {
        JSONObject res = new JSONObject();
        try {
            String host = sanitizeHost(activeHost.isEmpty() ? prefs.getString(KEY_HOST, "") : activeHost);
            String tok = prefs.getString(KEY_TOKEN, "").trim();
            if (host.isEmpty() || tok.isEmpty()) {
                res.put("ok", false);
                res.put("error", "尚未配对手机");
                return res.toString();
            }
            if (!isAllowedLanIpv4(host)) {
                res.put("ok", false);
                res.put("error", "仅允许局域网私有 IP");
                return res.toString();
            }
            HttpURLConnection conn = null;
            try {
                conn = openPhoneHttpConnection(host, "/api/clipboard/latest");
                conn.setRequestMethod("GET");
                conn.setConnectTimeout(3000);
                conn.setReadTimeout(4000);
                conn.setRequestProperty("X-MyComputer-Token", tok);
                int code = conn.getResponseCode();
                InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
                StringBuilder sb = new StringBuilder();
                if (is != null) {
                    BufferedReader r = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8));
                    String ln;
                    while ((ln = r.readLine()) != null) {
                        sb.append(ln);
                    }
                    r.close();
                }
                String body = sb.toString();
                if (code == 200) {
                    JSONObject obj = new JSONObject(body);
                    res.put("ok", true);
                    res.put("text", obj.optString("text", ""));
                } else if (code == 401) {
                    res.put("ok", false);
                    res.put("error", "手机鉴权失效，请重新配对");
                } else {
                    res.put("ok", false);
                    res.put("error", "拉取失败 (HTTP " + code + ")");
                }
            } catch (java.net.ConnectException ce) {
                res.put("ok", false);
                res.put("error", "手机端未在前台运行，请切回手机 My Computer");
            } catch (Exception e) {
                res.put("ok", false);
                res.put("error", "无法连接手机：" + e.getMessage());
            } finally {
                if (conn != null) conn.disconnect();
            }
        } catch (Exception ignored) {
        }
        return res.toString();
    }

    public String pushPhoneClipboard(String text) {
        JSONObject res = new JSONObject();
        try {
            String host = sanitizeHost(activeHost.isEmpty() ? prefs.getString(KEY_HOST, "") : activeHost);
            String tok = prefs.getString(KEY_TOKEN, "").trim();
            if (host.isEmpty() || tok.isEmpty()) {
                res.put("ok", false);
                res.put("error", "尚未配对手机");
                return res.toString();
            }
            if (!isAllowedLanIpv4(host)) {
                res.put("ok", false);
                res.put("error", "仅允许局域网私有 IP");
                return res.toString();
            }
            String payloadText = text == null ? "" : text;
            HttpURLConnection conn = null;
            try {
                conn = openPhoneHttpConnection(host, "/api/clipboard");
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setConnectTimeout(3000);
                conn.setReadTimeout(4000);
                conn.setRequestProperty("X-MyComputer-Token", tok);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                JSONObject req = new JSONObject();
                req.put("text", payloadText);
                byte[] bytes = req.toString().getBytes(StandardCharsets.UTF_8);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(bytes);
                }
                int code = conn.getResponseCode();
                if (code == 200) {
                    res.put("ok", true);
                    res.put("length", payloadText.length());
                } else if (code == 401) {
                    res.put("ok", false);
                    res.put("error", "手机鉴权失效，请重新配对");
                } else {
                    res.put("ok", false);
                    res.put("error", "发送失败 (HTTP " + code + ")");
                }
            } catch (java.net.ConnectException ce) {
                res.put("ok", false);
                res.put("error", "手机端未在前台运行，请切回手机 My Computer");
            } catch (Exception e) {
                res.put("ok", false);
                res.put("error", "无法连接设备：" + e.getMessage());
            } finally {
                if (conn != null) conn.disconnect();
            }
        } catch (Exception ignored) {
        }
        return res.toString();
    }

    public String getPairedPhoneHost() {
        String host = sanitizeHost(activeHost.isEmpty() ? prefs.getString(KEY_HOST, "") : activeHost);
        return isAllowedLanIpv4(host) ? host : "";
    }

    public String getPairedPhoneToken() {
        return prefs.getString(KEY_TOKEN, "").trim();
    }

    public String listPhoneFiles() {
        JSONObject res = new JSONObject();
        try {
            String host = getPairedPhoneHost();
            String tok = getPairedPhoneToken();
            if (host.isEmpty() || tok.isEmpty()) {
                res.put("ok", false);
                res.put("error", "尚未配对鸿蒙设备");
                return res.toString();
            }
            HttpURLConnection conn = null;
            try {
                conn = openPhoneHttpConnection(host, "/api/files/list");
                conn.setRequestMethod("GET");
                conn.setConnectTimeout(3000);
                conn.setReadTimeout(5000);
                conn.setRequestProperty("X-MyComputer-Token", tok);
                int code = conn.getResponseCode();
                InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
                StringBuilder sb = new StringBuilder();
                if (is != null) {
                    BufferedReader r = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8));
                    String ln;
                    while ((ln = r.readLine()) != null) {
                        sb.append(ln);
                    }
                    r.close();
                }
                if (code == 200) {
                    JSONObject obj = new JSONObject(sb.toString());
                    res.put("ok", true);
                    res.put("files", obj.optJSONArray("files"));
                } else if (code == 401) {
                    res.put("ok", false);
                    res.put("error", "鉴权失效，请重新配对");
                } else {
                    res.put("ok", false);
                    res.put("error", "获取文件列表失败 (HTTP " + code + ")");
                }
            } catch (java.net.ConnectException ce) {
                res.put("ok", false);
                res.put("error", "对方未在前台运行，请切回鸿蒙端 My Computer");
            } catch (Exception e) {
                res.put("ok", false);
                res.put("error", "无法连接鸿蒙设备：" + e.getMessage());
            } finally {
                if (conn != null) conn.disconnect();
            }
        } catch (Exception ignored) {
        }
        return res.toString();
    }

    public String ringPhone(String action, boolean silent) {
        JSONObject res = new JSONObject();
        try {
            String host = getPairedPhoneHost();
            String tok = getPairedPhoneToken();
            if (host.isEmpty() || tok.isEmpty()) {
                res.put("ok", false);
                res.put("error", "尚未配对鸿蒙设备");
                return res.toString();
            }
            JSONObject payload = new JSONObject();
            payload.put("action", "stop".equals(action) ? "stop" : "start");
            payload.put("duration", 25);
            payload.put("silent", silent);
            byte[] bodyBytes = payload.toString().getBytes(StandardCharsets.UTF_8);
            HttpURLConnection conn = null;
            try {
                conn = openPhoneHttpConnection(host, "/api/ring");
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(3000);
                conn.setReadTimeout(4500);
                conn.setDoOutput(true);
                conn.setRequestProperty("X-MyComputer-Token", tok);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                conn.setFixedLengthStreamingMode(bodyBytes.length);
                OutputStream os = conn.getOutputStream();
                os.write(bodyBytes);
                os.flush();
                os.close();
                int code = conn.getResponseCode();
                if (code == 200) {
                    res.put("ok", true);
                    res.put("silent", silent);
                } else if (code == 401) {
                    res.put("ok", false);
                    res.put("error", "鉴权失效，请重新配对");
                } else {
                    res.put("ok", false);
                    res.put("error", "响铃查找失败 (HTTP " + code + ")");
                }
            } catch (Exception e) {
                res.put("ok", false);
                res.put("error", "无法连接鸿蒙设备：" + e.getMessage());
            } finally {
                if (conn != null) conn.disconnect();
            }
        } catch (Exception ignored) {
        }
        return res.toString();
    }

    public String sendHarmonyCmd(String cmdJson) {
        JSONObject res = new JSONObject();
        try {
            String host = getPairedPhoneHost();
            String tok = getPairedPhoneToken();
            if (host.isEmpty() || tok.isEmpty()) {
                res.put("ok", false);
                res.put("error", "尚未配对鸿蒙设备");
                return res.toString();
            }
            byte[] bodyBytes = (cmdJson != null ? cmdJson : "{}").getBytes(StandardCharsets.UTF_8);
            HttpURLConnection conn = null;
            try {
                conn = openPhoneHttpConnection(host, "/api/cmd");
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(1500);
                conn.setReadTimeout(2500);
                conn.setDoOutput(true);
                conn.setRequestProperty("X-MyComputer-Token", tok);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                conn.setFixedLengthStreamingMode(bodyBytes.length);
                OutputStream os = conn.getOutputStream();
                os.write(bodyBytes);
                os.flush();
                os.close();
                int code = conn.getResponseCode();
                InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
                String body = readAll(is);
                if (code == 200) {
                    res.put("ok", true);
                } else if (code == 401) {
                    res.put("ok", false);
                    res.put("error", "鉴权失效，请重新配对");
                } else if (code == 503) {
                    res.put("ok", false);
                    res.put("error", "请先在鸿蒙电脑端开启无线调试并点击「连接本机无线调试」");
                } else {
                    res.put("ok", false);
                    res.put("error", body.isEmpty() ? ("控制失败 (HTTP " + code + ")") : body);
                }
            } catch (Exception e) {
                res.put("ok", false);
                res.put("error", "发送失败：" + e.getMessage());
            } finally {
                if (conn != null) conn.disconnect();
            }
        } catch (Exception ignored) {
        }
        return res.toString();
    }

    private void emitStatus() {
        StatusListener l = listener;
        if (l != null) {
            try {
                l.onStatusChanged(getStatusJson());
            } catch (Exception ignored) {
            }
        }
    }

    public void pairAndConnect(final String rawHost, final String rawCode) {
        final String host = sanitizeHost(rawHost);
        final String code = rawCode == null ? "" : rawCode.trim();
        if (host.isEmpty()) {
            lastError = "请输入手机局域网 IP（开热点通常为 192.168.43.1）";
            emitStatus();
            return;
        }
        if (!isAllowedLanIpv4(host)) {
            lastError = "仅允许连接局域网私有 IP（192.168.x.x / 10.x.x.x / 172.16-31.x.x）";
            emitStatus();
            return;
        }
        if (code.length() < 4) {
            lastError = "请在手机端点击右上角连接/添加弹窗查看 6 位配对码";
            emitStatus();
            return;
        }
        if (!pairingBusy.compareAndSet(false, true)) {
            return;
        }
        lastError = "";
        emitStatus();
        new Thread(new Runnable() {
            @Override
            public void run() {
                HttpURLConnection conn = null;
                try {
                    conn = openPairHttpConnection(host, "/api/pair");
                    conn.setInstanceFollowRedirects(false);
                    conn.setRequestMethod("POST");
                    conn.setConnectTimeout(3500);
                    conn.setReadTimeout(4500);
                    conn.setDoOutput(true);
                    conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    String modelName = Build.MODEL != null && !Build.MODEL.trim().isEmpty()
                            ? Build.MODEL.trim() : "Android Tablet";
                    JSONObject body = new JSONObject();
                    body.put("pin", code);
                    body.put("code", code);
                    body.put("name", modelName);
                    body.put("deviceName", modelName);
                    body.put("client", "android_tablet");
                    byte[] payload = body.toString().getBytes(StandardCharsets.UTF_8);
                    OutputStream os = conn.getOutputStream();
                    os.write(payload);
                    os.flush();
                    os.close();

                    int sc = conn.getResponseCode();
                    InputStream is = sc >= 200 && sc < 400 ? conn.getInputStream() : conn.getErrorStream();
                    String respText = readAll(is);
                    JSONObject res = new JSONObject(respText.isEmpty() ? "{}" : respText);
                    if (sc == 200 && res.optBoolean("ok", false)) {
                        String tok = res.optString("token", "").trim();
                        String devName = res.optString("device", "").trim();
                        if (devName.isEmpty()) {
                            devName = res.optString("deviceName", "鸿蒙手机").trim();
                        }
                        if (devName.isEmpty()) {
                            devName = "鸿蒙手机";
                        }
                        if (tok.isEmpty()) {
                            lastError = "手机未返回有效令牌";
                            emitStatus();
                            return;
                        }
                        SharedPreferences.Editor ed = prefs.edit()
                                .putString(KEY_HOST, host)
                                .putString(KEY_TOKEN, tok)
                                .putString(KEY_NAME, devName);
                        int advTlsPort = res.optInt("tlsPort", 0);
                        String advTlsFp = res.optString("tlsCertSha256", "").replaceAll("[^a-fA-F0-9]", "").toLowerCase(Locale.US);
                        if (advTlsPort > 0 && advTlsPort <= 65535 && advTlsFp.length() == 64) {
                            ed.putInt(KEY_TLS_PORT, advTlsPort)
                                    .putString(KEY_TLS_SHA256, advTlsFp)
                                    .putBoolean(KEY_TLS_LOCKED, true);
                        } else if (prefs.getBoolean(KEY_TLS_LOCKED, false)
                                && host.equals(prefs.getString(KEY_HOST, ""))) {
                            lastError = "拒绝明文降级：该设备已锁定 TLS 证书指纹，请先解除配对再重新配对";
                            emitStatus();
                            return;
                        } else {
                            ed.remove(KEY_TLS_PORT)
                                    .remove(KEY_TLS_SHA256)
                                    .remove(KEY_TLS_LOCKED);
                        }
                        ed.apply();
                        activeHost = host;
                        activeName = devName;
                        lastError = "";
                        pairingBusy.set(false);
                        startConnect(host, tok);
                    } else {
                        String err = res.optString("error", "");
                        lastError = err.isEmpty() ? ("配对失败（HTTP " + sc + "），请核对 6 位配对码") : err;
                        emitStatus();
                    }
                } catch (Exception e) {
                    lastError = "连不上手机 " + host + ":" + PHONE_HTTP_PORT + "，请确认同一 Wi-Fi/热点且手机 App 在运行";
                    emitStatus();
                } finally {
                    pairingBusy.set(false);
                    if (conn != null) {
                        conn.disconnect();
                    }
                }
            }
        }, "PhonePairWorker").start();
    }

    public void connectSaved(final String rawHost) {
        String host = sanitizeHost(rawHost);
        if (host.isEmpty()) {
            host = sanitizeHost(prefs.getString(KEY_HOST, ""));
        }
        String tok = prefs.getString(KEY_TOKEN, "").trim();
        if (host.isEmpty() || tok.isEmpty()) {
            lastError = "尚未配对手机，请先输入手机局域网 IP 和 6 位配对码";
            emitStatus();
            return;
        }
        if (!isAllowedLanIpv4(host)) {
            lastError = "仅允许连接局域网私有 IP（192.168.x.x / 10.x.x.x / 172.16-31.x.x）";
            emitStatus();
            return;
        }
        // Keep pinned TLS fingerprint across IP changes (same device certificate).
        prefs.edit().putString(KEY_HOST, host).apply();
        activeHost = host;
        lastError = "";
        startConnect(host, tok);
    }

    public void disconnect() {
        wantRunning = false;
        connGen++;
        Thread prev = workerThread;
        if (prev != null) {
            prev.interrupt();
        }
        closeActiveSockets();
        connected = false;
        transport = "offline";
        TabletCursorService svc = TabletCursorService.getInstance();
        if (svc != null) {
            svc.handleReleaseAll();
        }
        emitStatus();
    }

    private synchronized void startConnect(final String host, final String token) {
        wantRunning = true;
        final int myGen = ++connGen;
        Thread prev = workerThread;
        if (prev != null) {
            prev.interrupt();
        }
        closeActiveSockets();
        emitStatus();
        workerThread = new Thread(new Runnable() {
            @Override
            public void run() {
                runControlLoop(myGen, host, token);
            }
        }, "PhoneCtrlLoop");
        workerThread.start();
    }

    private void closeActiveSockets() {
        Socket s = activeTcpSock;
        activeTcpSock = null;
        if (s != null) {
            try { s.close(); } catch (Exception ignored) {}
        }
        DatagramSocket u = activeUdpSock;
        activeUdpSock = null;
        if (u != null) {
            try { u.close(); } catch (Exception ignored) {}
        }
    }

    private void runControlLoop(final int myGen, final String host, final String token) {
        if (!isAllowedLanIpv4(host)) {
            lastError = "仅允许连接局域网私有 IP（192.168.x.x / 10.x.x.x / 172.16-31.x.x）";
            wantRunning = false;
            connected = false;
            transport = "offline";
            emitStatus();
            return;
        }
        long backoffMs = 1000L;
        while (wantRunning && myGen == connGen) {
            Socket tcp = null;
            DatagramSocket udp = null;
            Thread udpThread = null;
            boolean wasConnected = false;
            String prevErr = lastError;
            try {
                udp = new DatagramSocket(0);
                udp.setReceiveBufferSize(262144);
                activeUdpSock = udp;
                final int localUdpPort = udp.getLocalPort();

                boolean useTlsCtrl = prefs.getBoolean(KEY_TLS_LOCKED, false);
                String pinnedSha = prefs.getString(KEY_TLS_SHA256, "").trim().toLowerCase(Locale.US);
                if (useTlsCtrl && pinnedSha.length() == 64) {
                    javax.net.ssl.SSLSocketFactory sf = buildPinnedSocketFactory(pinnedSha);
                    Socket rawTcp = new Socket();
                    try {
                        rawTcp.connect(new InetSocketAddress(host, PHONE_TLS_CTRL_PORT), 2500);
                        javax.net.ssl.SSLSocket sslTcp = (javax.net.ssl.SSLSocket) sf.createSocket(
                                rawTcp, host, PHONE_TLS_CTRL_PORT, true);
                        sslTcp.setTcpNoDelay(true);
                        sslTcp.setSoTimeout(3000);
                        sslTcp.startHandshake();
                        tcp = sslTcp;
                    } catch (Exception tlsEx) {
                        if (tcp == null) {
                            try { rawTcp.close(); } catch (Exception ignored) {}
                        }
                        throw tlsEx;
                    }
                } else {
                    if (useTlsCtrl) {
                        throw new SecurityException("TLS control port locked but certificate fingerprint missing");
                    }
                    tcp = new Socket();
                    tcp.connect(new InetSocketAddress(host, PHONE_CTRL_PORT), 2500);
                    tcp.setTcpNoDelay(true);
                    tcp.setSoTimeout(3000);
                }
                activeTcpSock = tcp;

                final String localIp = tcp.getLocalAddress().getHostAddress();
                final String nonce = randomHex(8);
                final OutputStream tcpOut = tcp.getOutputStream();
                String authLine = "AUTH " + token + " UDP=" + localIp + ":" + localUdpPort + " NONCE=" + nonce + " MAC=hmac256\n";
                tcpOut.write(authLine.getBytes(StandardCharsets.UTF_8));
                tcpOut.flush();

                BufferedReader br = new BufferedReader(
                        new InputStreamReader(tcp.getInputStream(), StandardCharsets.UTF_8));
                String first = br.readLine();
                if (!"OK".equals(first != null ? first.trim() : "")) {
                    lastError = "手机鉴权未通过，请重新输入手机配对码";
                    connected = false;
                    transport = "offline";
                    wantRunning = false;
                    emitStatus();
                    break;
                }

                tcp.setSoTimeout(4500);
                connected = true;
                wasConnected = true;
                transport = "wifi_tcp";
                lastError = "";
                emitStatus();

                final DatagramSocket udpRef = udp;
                final Socket tcpRef = tcp;
                final InetAddress phoneAddr = tcp.getInetAddress();
                udpThread = new Thread(new Runnable() {
                    @Override
                    public void run() {
                        runUdpLoop(myGen, udpRef, tcpRef, phoneAddr, token, nonce);
                    }
                }, "PhoneUdpFastPath");
                udpThread.start();

                String line;
                while (wantRunning && myGen == connGen && (line = br.readLine()) != null) {
                    String trimmed = line.trim();
                    if (trimmed.isEmpty()) {
                        continue;
                    }
                    dispatchJsonCommand(trimmed);
                }
            } catch (java.net.ConnectException ce) {
                if (wantRunning && myGen == connGen) {
                    lastError = wasConnected
                            ? "手机端可能已切后台，切回前台将自动恢复连接..."
                            : "手机端未在前台运行（打开手机 My Computer 后将自动连上）";
                }
            } catch (java.net.SocketTimeoutException ste) {
                if (wantRunning && myGen == connGen) {
                    lastError = wasConnected
                            ? "连接超时，正在自动重连..."
                            : "无法访问手机 IP，请确认与手机在同一 Wi-Fi 或热点下";
                }
            } catch (Exception e) {
                if (wantRunning && myGen == connGen) {
                    lastError = wasConnected ? "连接中断，正在自动重连..." : "正在等待手机控制通道响应...";
                }
            } finally {
                connected = false;
                transport = "offline";
                if (activeTcpSock == tcp) activeTcpSock = null;
                if (activeUdpSock == udp) activeUdpSock = null;
                if (tcp != null) {
                    try { tcp.close(); } catch (Exception ignored) {}
                }
                if (udp != null) {
                    try { udp.close(); } catch (Exception ignored) {}
                }
                if (udpThread != null) {
                    udpThread.interrupt();
                }
                if (wasConnected) {
                    TabletCursorService svc = TabletCursorService.getInstance();
                    if (svc != null) {
                        svc.handleReleaseAll();
                    }
                }
                boolean errChanged = (prevErr == null ? "" : prevErr).equals(lastError == null ? "" : lastError) == false;
                if (myGen == connGen && (wasConnected || !wantRunning || errChanged)) {
                    emitStatus();
                }
            }
            if (wantRunning && myGen == connGen) {
                backoffMs = wasConnected ? 1000L : Math.min(backoffMs * 2L, 10000L);
                try { Thread.sleep(backoffMs); } catch (InterruptedException ignored) {}
            }
        }
    }

    private void runUdpLoop(
            int myGen,
            DatagramSocket udp,
            Socket tcp,
            InetAddress allowedAddr,
            String token,
            String nonce) {
        byte[] buf = new byte[512];
        long lastSeq = 0L;
        boolean lockedHmac256 = false;
        while (wantRunning && myGen == connGen && !udp.isClosed()) {
            try {
                DatagramPacket pkt = new DatagramPacket(buf, buf.length);
                udp.receive(pkt);
                if (allowedAddr != null && pkt.getAddress() != null
                        && !allowedAddr.getHostAddress().equals(pkt.getAddress().getHostAddress())) {
                    continue;
                }
                String text = new String(pkt.getData(), 0, pkt.getLength(), StandardCharsets.UTF_8).trim();
                String[] parts = text.split(" ");
                if (parts.length < 4) {
                    continue;
                }
                long seq = Long.parseLong(parts[0]);
                String mac = parts[1];
                StringBuilder cmdSb = new StringBuilder();
                for (int i = 2; i < parts.length; i++) {
                    if (i > 2) cmdSb.append(' ');
                    cmdSb.append(parts[i]);
                }
                String msg = token + ":" + nonce + ":" + seq + ":" + cmdSb.toString();
                boolean macOk = false;
                if (mac.length() == 32) {
                    String expectedHmac = hmacSha256Hex(token, nonce + ":" + seq + ":" + cmdSb.toString());
                    if (expectedHmac.length() >= 32 && constantTimeEquals(mac, expectedHmac.substring(0, 32))) {
                        macOk = true;
                        lockedHmac256 = true;
                    }
                } else if (!lockedHmac256 && mac.length() == 16) {
                    String expectedLegacy = sha256Hex(msg);
                    if (expectedLegacy.length() >= 16 && constantTimeEquals(mac, expectedLegacy.substring(0, 16))) {
                        macOk = true;
                    }
                }
                if (!macOk) {
                    continue;
                }
                String op = parts[2];
                if ("P".equals(op) && seq == 0L) {
                    if (parts.length >= 4 && constantTimeEquals(parts[3], nonce)) {
                        try {
                            synchronized (tcp) {
                                OutputStream os = tcp.getOutputStream();
                                os.write(("UDP_OK " + nonce + "\n").getBytes(StandardCharsets.UTF_8));
                                os.flush();
                            }
                            if (!"wifi_udp".equals(transport)) {
                                transport = "wifi_udp";
                                emitStatus();
                            }
                        } catch (Exception ignored) {
                        }
                    }
                    continue;
                }
                if (seq <= lastSeq) {
                    continue;
                }
                lastSeq = seq;
                TabletCursorService svc = TabletCursorService.getInstance();
                if (svc == null) {
                    continue;
                }
                if ("M".equals(op) && parts.length >= 5) {
                    svc.handleMove(Integer.parseInt(parts[3]), Integer.parseInt(parts[4]));
                } else if ("S".equals(op) && parts.length >= 4) {
                    svc.handleScroll(Integer.parseInt(parts[3]), false);
                } else if ("H".equals(op) && parts.length >= 4) {
                    svc.handleScroll(Integer.parseInt(parts[3]), true);
                }
            } catch (Exception ignored) {
                if (udp.isClosed()) {
                    break;
                }
            }
        }
    }

    private void dispatchJsonCommand(String jsonLine) {
        try {
            JSONObject cmd = new JSONObject(jsonLine);
            String type = cmd.optString("type", "");
            if ("ping".equals(type) || "files_changed".equals(type)) {
                return;
            }
            TabletCursorService svc = TabletCursorService.getInstance();
            if (svc == null) {
                return;
            }
            if ("move".equals(type)) {
                svc.handleMove(cmd.optInt("dx", 0), cmd.optInt("dy", 0));
            } else if ("click".equals(type)) {
                svc.handleClick(cmd.optString("button", "left"));
            } else if ("mouse_btn".equals(type)) {
                svc.handleMouseBtn(cmd.optString("button", "left"), cmd.optString("state", ""));
            } else if ("scroll".equals(type)) {
                svc.handleScroll(cmd.optInt("delta", 0), false);
            } else if ("hscroll".equals(type)) {
                svc.handleScroll(cmd.optInt("delta", 0), true);
            } else if ("release_all".equals(type)) {
                svc.handleReleaseAll();
            } else if ("key".equals(type)) {
                int vk = cmd.optInt("vk", -1);
                String state = cmd.optString("state", "tap");
                if (!"up".equals(state)) {
                    boolean shift = false;
                    boolean ctrl = false;
                    JSONArray mods = cmd.optJSONArray("mods");
                    if (mods != null) {
                        for (int i = 0; i < mods.length(); i++) {
                            String m = mods.optString(i, "").toLowerCase(Locale.ROOT);
                            if ("shift".equals(m)) shift = true;
                            if ("ctrl".equals(m)) ctrl = true;
                        }
                    }
                    svc.handleKey(vk, shift, ctrl);
                }
            } else if ("text".equals(type)) {
                String txt = cmd.optString("text", "");
                if (!txt.isEmpty()) {
                    svc.handleText(txt);
                }
            } else if ("action".equals(type)) {
                String name = cmd.optString("name", "").trim().toLowerCase(Locale.ROOT);
                if ("task_view".equals(name) || "alt_tab".equals(name) || "alt_shift_tab".equals(name)) {
                    svc.handleGlobalNav("recents");
                } else if ("desktop".equals(name)) {
                    svc.handleGlobalNav("home");
                } else if ("back".equals(name) || "browser_back".equals(name)) {
                    svc.handleGlobalNav("back");
                }
            } else if ("hotkey".equals(type)) {
                JSONArray keys = cmd.optJSONArray("keys");
                if (keys != null) {
                    String joined = keys.toString().toLowerCase(Locale.ROOT);
                    if (joined.contains("tab") || joined.contains("task")) {
                        svc.handleGlobalNav("recents");
                    } else if (joined.contains("\"d\"") || joined.contains("win")) {
                        svc.handleGlobalNav("home");
                    }
                }
            }
        } catch (Exception ignored) {
        }
    }

    private static String sanitizeHost(String raw) {
        if (raw == null) return "";
        String s = raw.trim();
        s = s.replace("http://", "").replace("https://", "");
        int at = s.lastIndexOf('@');
        if (at >= 0) s = s.substring(at + 1);
        int slash = s.indexOf('/');
        if (slash >= 0) s = s.substring(0, slash);
        int colon = s.indexOf(':');
        if (colon >= 0) s = s.substring(0, colon);
        return s.trim();
    }

    private static boolean isAllowedLanIpv4(String host) {
        if (host == null || host.isEmpty() || host.length() > 15) {
            return false;
        }
        String[] parts = host.split("\\.", -1);
        if (parts.length != 4) {
            return false;
        }
        int[] oct = new int[4];
        for (int i = 0; i < 4; i++) {
            String p = parts[i];
            if (p.isEmpty() || p.length() > 3) {
                return false;
            }
            for (int j = 0; j < p.length(); j++) {
                char ch = p.charAt(j);
                if (ch < '0' || ch > '9') {
                    return false;
                }
            }
            int v = Integer.parseInt(p);
            if (v < 0 || v > 255) {
                return false;
            }
            oct[i] = v;
        }
        int a = oct[0];
        int b = oct[1];
        if (a == 10) return true;
        if (a == 192 && b == 168) return true;
        if (a == 172 && b >= 16 && b <= 31) return true;
        if (a == 127 && b == 0 && oct[2] == 0 && oct[3] == 1) return true;
        return false;
    }

    private static String readAll(InputStream is) {
        if (is == null) return "";
        try {
            BufferedReader br = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = br.readLine()) != null) {
                sb.append(line);
            }
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    private static String randomHex(int bytesLen) {
        byte[] b = new byte[bytesLen];
        new SecureRandom().nextBytes(b);
        StringBuilder sb = new StringBuilder(bytesLen * 2);
        for (byte x : b) {
            sb.append(String.format(Locale.US, "%02x", x & 0xff));
        }
        return sb.toString();
    }

    private static String sha256Hex(String input) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] dig = md.digest(input.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder(dig.length * 2);
            for (byte x : dig) {
                sb.append(String.format(Locale.US, "%02x", x & 0xff));
            }
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    private static String hmacSha256Hex(String key, String message) {
        try {
            javax.crypto.Mac mac = javax.crypto.Mac.getInstance("HmacSHA256");
            javax.crypto.spec.SecretKeySpec keySpec = new javax.crypto.spec.SecretKeySpec(
                    key.getBytes(StandardCharsets.UTF_8), "HmacSHA256");
            mac.init(keySpec);
            byte[] dig = mac.doFinal(message.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder(dig.length * 2);
            for (byte x : dig) {
                sb.append(String.format(Locale.US, "%02x", x & 0xff));
            }
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    private static boolean constantTimeEquals(String a, String b) {
        if (a == null || b == null || a.length() != b.length()) return false;
        int diff = 0;
        for (int i = 0; i < a.length(); i++) {
            diff |= (a.charAt(i) ^ b.charAt(i));
        }
        return diff == 0;
    }
}
