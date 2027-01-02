package com.pivotlink.tablet;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.ActivityInfo;
import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothClass;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothSocket;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.database.Cursor;
import android.graphics.Color;
import android.hardware.Sensor;
import android.hardware.SensorManager;
import android.net.Uri;
import android.net.http.SslCertificate;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.VibrationAttributes;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.MediaStore;
import android.provider.OpenableColumns;
import android.provider.Settings;
import android.util.Base64;
import android.util.DisplayMetrics;
import android.view.HapticFeedbackConstants;
import android.view.KeyEvent;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.view.inputmethod.InputMethodManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.X509Certificate;
import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLSession;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.net.ssl.SSLSocketFactory;
import org.json.JSONArray;
import org.json.JSONObject;

public class MainActivity extends Activity {
    private static final String ASSET_URL = "file:///android_asset/tablet.html";
    private static final String PREFS_NAME = "mycomputer_prefs";
    private static final String PREF_SERVER_URL = "paired_url";
    private static final String PREF_TOKEN = "paired_token";
    private static final String PREF_TLS_FP = "pinned_tls_fp";
    private static final String PREF_TLS_FPS = "pinned_tls_fps";
    private static final int FILE_CHOOSER_REQ = 1001;
    private static final int REQ_CAMERA_PERM = 1002;
    private static final int REQ_BT_PERM = 1003;
    private static final int NATIVE_UPLOAD_REQ = 1004;
    private static final int PHONE_UPLOAD_REQ = 1005;
    private volatile String pendingNativeUploadUrl = "";
    private volatile String pendingNativeUploadToken = "";
    private static final UUID SPP_UUID = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");
    private volatile String pinnedTlsFp = "";
    private final java.util.concurrent.ConcurrentHashMap<String, String> pinnedTlsFpMap = new java.util.concurrent.ConcurrentHashMap<>();
    private PermissionRequest pendingWebPermRequest = null;

    // Native Bluetooth SPP (RFCOMM) zero-Wi-Fi client state
    private final Object btLock = new Object();
    private BluetoothSocket btSocket = null;
    private volatile BluetoothSocket pendingBtSocket = null;
    private final AtomicBoolean btConnecting = new AtomicBoolean(false);
    private OutputStream btOut = null;
    private volatile boolean btConnected = false;
    private volatile String btDeviceName = "";
    private volatile String btDeviceAddress = "";
    private final ExecutorService btSendPool = Executors.newSingleThreadExecutor();

    private FrameLayout rootLayout;
    private WebView webView;
    private ValueCallback<Uri[]> fileCallback;
    private Vibrator vibrator;
    // Dedicated bounded FIFO HTTP/1.1 command worker: coalesces consecutive move frames,
    // preserves release/up commands under backpressure, and reuses HTTP/1.1 Keep-Alive sockets.
    private static final int CMD_QUEUE_MAX = 48;
    private final Object cmdQueueLock = new Object();
    private final ArrayDeque<CmdTask> cmdQueue = new ArrayDeque<>();
    private volatile boolean cmdWorkerRunning = true;
    private Thread cmdWorkerThread;
    private volatile String lastCmdUrl = "";
    private volatile String lastCmdToken = "";
    private volatile boolean lastCmdFailed = false;
    private static final int PC_DISCOVERY_PORT = 19812;
    private volatile boolean discoveryRunning = false;
    private Thread discoveryThread;
    private DatagramSocket discoverySocket;
    private final ConcurrentHashMap<String, JSONObject> discoveredPcs = new ConcurrentHashMap<>();
    private final ExecutorService nativeFetchPool = Executors.newFixedThreadPool(8);
    private final ExecutorService hmCmdPool = Executors.newSingleThreadExecutor();
    private volatile String cachedSslFp = null;
    private volatile SSLSocketFactory cachedSslSocketFactory = null;
    private volatile boolean volumeMouseMode = false;
    private boolean volLeftHeld = false;
    private boolean volRightHeld = false;
    private volatile ImuMouseTracker imuMouseTracker = null;
    private volatile boolean activityDestroyed = false;
    private volatile boolean activityResumed = false;
    private final Object flyMouseLifecycleLock = new Object();
    private volatile boolean flyMouseRunIntent = false;
    private volatile String flyMouseMode = "gyro";
    private volatile double flyMouseDpi = 1.2;
    private volatile boolean flyMouseInvert = false;
    private final java.util.concurrent.atomic.AtomicInteger flyMouseGen = new java.util.concurrent.atomic.AtomicInteger(0);
    private final Handler flyMouseUiHandler = new Handler(Looper.getMainLooper());
    private final Runnable flyMouseFlushRunnable = this::flushFlyMouseDeltas;
    private final Object flyMouseDeltaLock = new Object();
    private long pendingFlyMouseDx = 0L;
    private long pendingFlyMouseDy = 0L;
    private boolean flyMouseDeltaFlushScheduled = false;
    private long lastFlyFlushUptimeMs = 0L;
    private static final long FLY_DELTA_MAX_ABS = 2000L;
    private static final long FLY_DELTA_STALE_MS = 100L;
    private static final long FLY_DELTA_FRAME_MS = 16L;
    private final TabletPointerReceiver.StatusListener phoneStatusListener = this::dispatchPhoneTouchpadStatusToWeb;

    private ImuMouseTracker getOrCreateImuMouseTracker() {
        synchronized (flyMouseLifecycleLock) {
            if (activityDestroyed) {
                return null;
            }
            if (imuMouseTracker == null) {
                imuMouseTracker = new ImuMouseTracker(getApplicationContext(), new ImuMouseTracker.Listener() {
                    @Override
                    public void onDelta(final int dx, final int dy) {
                        enqueueFlyMouseDelta(dx, dy);
                    }

                    @Override
                    public void onTelemetry(final String json) {
                        final WebView wv = webView;
                        if (activityDestroyed || isFinishing() || isDestroyed() || wv == null) {
                            return;
                        }
                        wv.evaluateJavascript(
                                "if(window.__onFlyMouseTelemetry){try{window.__onFlyMouseTelemetry("
                                        + JSONObject.quote(json) + ");}catch(_e){}}",
                                null);
                    }
                });
            }
            return imuMouseTracker;
        }
    }

    private void enqueueFlyMouseDelta(int dx, int dy) {
        synchronized (flyMouseDeltaLock) {
            pendingFlyMouseDx += dx;
            pendingFlyMouseDy += dy;
            if (!flyMouseDeltaFlushScheduled) {
                flyMouseDeltaFlushScheduled = true;
                long elapsed = android.os.SystemClock.uptimeMillis() - lastFlyFlushUptimeMs;
                if (elapsed >= FLY_DELTA_FRAME_MS) {
                    flyMouseUiHandler.post(flyMouseFlushRunnable);
                } else {
                    flyMouseUiHandler.postDelayed(flyMouseFlushRunnable, Math.max(1L, FLY_DELTA_FRAME_MS - elapsed));
                }
            }
        }
    }

    private static long clampFlyDelta(long value) {
        return Math.max(-FLY_DELTA_MAX_ABS, Math.min(FLY_DELTA_MAX_ABS, value));
    }

    private void flushFlyMouseDeltas() {
        if (!flyMouseRunIntent || activityDestroyed || isFinishing() || isDestroyed()) {
            synchronized (flyMouseDeltaLock) {
                pendingFlyMouseDx = 0L;
                pendingFlyMouseDy = 0L;
                flyMouseDeltaFlushScheduled = false;
            }
            return;
        }
        final long dx;
        final long dy;
        synchronized (flyMouseDeltaLock) {
            long nowMs = android.os.SystemClock.uptimeMillis();
            boolean staleBacklog = lastFlyFlushUptimeMs > 0L
                    && (nowMs - lastFlyFlushUptimeMs) > FLY_DELTA_STALE_MS
                    && (Math.abs(pendingFlyMouseDx) > FLY_DELTA_MAX_ABS || Math.abs(pendingFlyMouseDy) > FLY_DELTA_MAX_ABS);
            lastFlyFlushUptimeMs = nowMs;
            if (staleBacklog) {
                pendingFlyMouseDx = 0L;
                pendingFlyMouseDy = 0L;
                dx = 0L;
                dy = 0L;
            } else {
                dx = clampFlyDelta(pendingFlyMouseDx);
                dy = clampFlyDelta(pendingFlyMouseDy);
                pendingFlyMouseDx -= dx;
                pendingFlyMouseDy -= dy;
            }
        }
        if ((dx != 0L || dy != 0L) && flyMouseRunIntent && !activityDestroyed && !isFinishing() && !isDestroyed()) {
            final String u = normalizeCmdEndpoint(lastCmdUrl);
            final String tok = lastCmdToken;
            final WebView wv = webView;
            if (!btConnected && !u.isEmpty() && tok != null && !tok.isEmpty() && isAllowedLanHttpUrl(u)) {
                dispatchNativeCmd(u, tok, "{\"type\":\"move\",\"dx\":" + dx + ",\"dy\":" + dy + "}");
            } else if (wv != null) {
                wv.evaluateJavascript(
                        "if(window.__onFlyMouseDelta){window.__onFlyMouseDelta(" + dx + "," + dy + ");}",
                        null);
            }
        }
        synchronized (flyMouseDeltaLock) {
            if (flyMouseRunIntent && (pendingFlyMouseDx != 0L || pendingFlyMouseDy != 0L)) {
                flyMouseUiHandler.postDelayed(flyMouseFlushRunnable, FLY_DELTA_FRAME_MS);
            } else {
                flyMouseDeltaFlushScheduled = false;
            }
        }
    }

    private void clearPendingFlyMouseDeltas() {
        synchronized (flyMouseDeltaLock) {
            pendingFlyMouseDx = 0L;
            pendingFlyMouseDy = 0L;
            flyMouseDeltaFlushScheduled = false;
        }
        flyMouseUiHandler.removeCallbacks(flyMouseFlushRunnable);
    }

    private int getCurrentDisplayRotation() {
        try {
            return getWindowManager().getDefaultDisplay().getRotation();
        } catch (Exception ignored) {
            return android.view.Surface.ROTATION_0;
        }
    }

    private boolean isTabletDeviceInternal() {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                WindowManager wm = getWindowManager();
                if (wm != null) {
                    android.graphics.Rect bounds = wm.getMaximumWindowMetrics().getBounds();
                    float density = getResources().getDisplayMetrics().density;
                    if (density > 0f && bounds.width() > 0 && bounds.height() > 0) {
                        float minDp = Math.min(bounds.width(), bounds.height()) / density;
                        return minDp >= 600f;
                    }
                }
            }
            Configuration cfg = getResources().getConfiguration();
            if (cfg.smallestScreenWidthDp != Configuration.SMALLEST_SCREEN_WIDTH_DP_UNDEFINED) {
                return cfg.smallestScreenWidthDp >= 600;
            }
            int layout = cfg.screenLayout & Configuration.SCREENLAYOUT_SIZE_MASK;
            return layout >= Configuration.SCREENLAYOUT_SIZE_LARGE;
        } catch (Throwable ignored) {
            return true;
        }
    }

    private boolean hasFlyMouseSensorsInternal() {
        try {
            SensorManager sm = (SensorManager) getApplicationContext().getSystemService(Context.SENSOR_SERVICE);
            if (sm == null) return false;
            return sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER) != null
                    && sm.getDefaultSensor(Sensor.TYPE_GYROSCOPE) != null;
        } catch (Throwable ignored) {
            return false;
        }
    }

    private void resumeFlyMouseIfNeeded() {
        final WebView wv = webView;
        if (wv == null) return;
        final int gen;
        boolean needSyncVisibility = false;
        synchronized (flyMouseLifecycleLock) {
            if (!flyMouseRunIntent || !activityResumed || activityDestroyed || isFinishing() || isDestroyed()) {
                return;
            }
            if (isTabletDeviceInternal() || !hasFlyMouseSensorsInternal()) {
                flyMouseRunIntent = false;
                clearPendingFlyMouseDeltas();
                if (imuMouseTracker != null) {
                    imuMouseTracker.stop();
                }
                needSyncVisibility = true;
                gen = -1;
            } else {
                gen = flyMouseGen.get();
            }
        }
        if (needSyncVisibility) {
            wv.evaluateJavascript("window.__syncFlyEntryVisibility && window.__syncFlyEntryVisibility()", null);
            return;
        }
        wv.evaluateJavascript(
                "!!(window.__isFlyMouseResumeWanted && window.__isFlyMouseResumeWanted())",
                value -> {
                    final String error;
                    boolean notifyStopped = false;
                    synchronized (flyMouseLifecycleLock) {
                        if (gen != flyMouseGen.get() || !flyMouseRunIntent || !activityResumed || activityDestroyed || isFinishing() || isDestroyed()) {
                            return;
                        }
                        if (!"true".equals(value)) {
                            flyMouseRunIntent = false;
                            notifyStopped = true;
                            error = null;
                        } else if (isTabletDeviceInternal() || !hasFlyMouseSensorsInternal()) {
                            flyMouseRunIntent = false;
                            return;
                        } else {
                            ImuMouseTracker tracker = getOrCreateImuMouseTracker();
                            if (tracker == null) {
                                flyMouseRunIntent = false;
                                return;
                            }
                            tracker.setDisplayRotation(getCurrentDisplayRotation());
                            tracker.setDpiScale(flyMouseDpi);
                            tracker.setInvertAxes(flyMouseInvert);
                            error = tracker.start(flyMouseMode);
                            if (error != null && !error.isEmpty()) {
                                flyMouseRunIntent = false;
                            }
                        }
                    }
                    final WebView wvState = webView;
                    if (wvState != null) {
                        if (notifyStopped) {
                            wvState.evaluateJavascript(
                                    "window.__onFlyMouseNativeState && window.__onFlyMouseNativeState(false,'')", null);
                        } else if (error == null || error.isEmpty()) {
                            wvState.evaluateJavascript(
                                    "window.__onFlyMouseNativeState && window.__onFlyMouseNativeState(true,'')", null);
                        } else {
                            wvState.evaluateJavascript(
                                    "window.__onFlyMouseNativeState && window.__onFlyMouseNativeState(false," +
                                            JSONObject.quote(error) + ")", null);
                        }
                    }
                });
    }

    private void dispatchPhoneTouchpadStatusToWeb(final String statusJson) {
        runOnUiThread(() -> {
            if (webView != null) {
                try {
                    webView.evaluateJavascript(
                            "if(window.__onPhoneTouchpadStatus){try{window.__onPhoneTouchpadStatus("
                                    + JSONObject.quote(statusJson) + ");}catch(_e){}}",
                            null);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private TabletPointerReceiver getPhonePointerReceiver() {
        TabletPointerReceiver r = TabletPointerReceiver.getOrCreate(this);
        r.setStatusListener(phoneStatusListener);
        return r;
    }

    private static boolean isAllowedLanHttpUrl(String rawUrl) {
        return LanUrlPolicy.isAllowedLanHttpUrl(rawUrl);
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        Window win = getWindow();
        win.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        win.setStatusBarColor(Color.TRANSPARENT);
        win.setNavigationBarColor(Color.TRANSPARENT);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            WindowManager.LayoutParams lp = win.getAttributes();
            lp.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            win.setAttributes(lp);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            win.setDecorFitsSystemWindows(false);
        }

        vibrator = (Vibrator) getSystemService(VIBRATOR_SERVICE);
        loadSavedPcPrefs();
        startCmdWorker();
        startPcDiscovery();

        rootLayout = new FrameLayout(this);
        rootLayout.setBackgroundColor(Color.parseColor("#101216"));

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#101216"));
        setupWebView(webView);
        rootLayout.addView(webView, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        setContentView(rootLayout);
        applyImmersiveMode();
        webView.loadUrl(ASSET_URL);
        handleShareIntent(getIntent());
    }

    private void loadSavedPcPrefs() {
        try {
            SharedPreferences sp = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
            String u = sp.getString(PREF_SERVER_URL, "");
            String t = sp.getString(PREF_TOKEN, "");
            String fp = sp.getString(PREF_TLS_FP, "");
            String fpsJson = sp.getString(PREF_TLS_FPS, "");
            if (u != null && !u.isEmpty()) lastCmdUrl = normalizeCmdEndpoint(u);
            if (t != null && !t.isEmpty()) lastCmdToken = t;
            if (fpsJson != null && !fpsJson.isEmpty()) {
                JSONObject obj = new JSONObject(fpsJson);
                java.util.Iterator<String> it = obj.keys();
                while (it.hasNext()) {
                    String h = it.next();
                    String v = obj.optString(h, "").trim().toUpperCase();
                    if (h != null && !h.isEmpty() && v.matches("[0-9A-F]{64}")) {
                        pinnedTlsFpMap.put(h.toLowerCase(), v);
                    }
                }
            }
            if (fp != null && !fp.isEmpty()) {
                String cleanFp = fp.trim().toUpperCase();
                pinnedTlsFp = cleanFp;
                if (u != null && !u.isEmpty()) {
                    try {
                        String host = new URL(u).getHost();
                        if (host != null && !host.isEmpty() && !pinnedTlsFpMap.containsKey(host.toLowerCase())) {
                            pinnedTlsFpMap.put(host.toLowerCase(), cleanFp);
                        }
                    } catch (Exception ignored) {}
                }
            }
        } catch (Exception ignored) {
        }
    }

    private String resolvePairedHost() {
        try {
            if (lastCmdUrl != null && !lastCmdUrl.isEmpty()) {
                String h = new URL(lastCmdUrl).getHost();
                if (h != null && !h.isEmpty()) return h.toLowerCase();
            }
        } catch (Exception ignored) {
        }
        return "";
    }

    private String getPinnedFpForHost(String host) {
        if (host != null && !host.isEmpty()) {
            String key = host.toLowerCase();
            String v = pinnedTlsFpMap.get(key);
            if (v != null && !v.isEmpty()) return v;
            String pairedHost = resolvePairedHost();
            if (!pairedHost.isEmpty() && pairedHost.equals(key) && pinnedTlsFp != null && !pinnedTlsFp.isEmpty()) {
                return pinnedTlsFp;
            }
        }
        return "";
    }

    private void savePinnedFp(String fp) {
        savePinnedFpForHost(resolvePairedHost(), fp, true);
    }

    private void savePinnedFpForHost(String host, String fp) {
        savePinnedFpForHost(host, fp, false);
    }

    private void savePinnedFpForHost(String host, String fp, boolean allowOverwrite) {
        if (fp == null) return;
        String clean = fp.trim().toUpperCase();
        if (!clean.matches("[0-9A-F]{64}")) return;
        String key = (host != null) ? host.trim().toLowerCase() : "";
        if (!key.isEmpty()) {
            String existing = pinnedTlsFpMap.get(key);
            if (existing != null && !existing.isEmpty() && !existing.equalsIgnoreCase(clean) && !allowOverwrite) {
                return;
            }
            pinnedTlsFpMap.put(key, clean);
        } else if (!allowOverwrite && pinnedTlsFp != null && !pinnedTlsFp.isEmpty() && !pinnedTlsFp.equalsIgnoreCase(clean)) {
            return;
        }
        pinnedTlsFp = clean;
        cachedSslSocketFactory = null;
        cachedSslFp = "";
        try {
            JSONObject obj = new JSONObject();
            for (java.util.Map.Entry<String, String> entry : pinnedTlsFpMap.entrySet()) {
                obj.put(entry.getKey(), entry.getValue());
            }
            getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                    .edit()
                    .putString(PREF_TLS_FP, clean)
                    .putString(PREF_TLS_FPS, obj.toString())
                    .apply();
        } catch (Exception ignored) {
        }
    }

    private static String sha256Hex(byte[] data) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] dig = md.digest(data);
            StringBuilder sb = new StringBuilder(dig.length * 2);
            for (byte b : dig) {
                sb.append(String.format("%02X", b & 0xFF));
            }
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    private static boolean isPrivateOrLoopbackHost(String host) {
        if (host == null || host.isEmpty()) return false;
        if ("localhost".equalsIgnoreCase(host) || "127.0.0.1".equals(host) || "::1".equals(host)) return true;
        String[] parts = host.split("\\.");
        if (parts.length != 4) return false;
        int[] oct = new int[4];
        try {
            for (int i = 0; i < 4; i++) {
                if (parts[i].isEmpty() || parts[i].length() > 3) return false;
                for (int j = 0; j < parts[i].length(); j++) {
                    char ch = parts[i].charAt(j);
                    if (ch < '0' || ch > '9') return false;
                }
                oct[i] = Integer.parseInt(parts[i]);
                if (oct[i] < 0 || oct[i] > 255) return false;
            }
        } catch (Exception ignored) {
            return false;
        }
        if (oct[0] == 10 || oct[0] == 127) return true;
        if (oct[0] == 192 && oct[1] == 168) return true;
        if (oct[0] == 172 && oct[1] >= 16 && oct[1] <= 31) return true;
        if (oct[0] == 169 && oct[1] == 254) return true;
        return false;
    }

    private synchronized SSLSocketFactory getPinnedSslSocketFactory(final String expectedFp, final String targetHost) throws Exception {
        String key = (expectedFp != null ? expectedFp : "") + "|" + (targetHost != null ? targetHost : "");
        if (cachedSslSocketFactory != null && key.equals(cachedSslFp)) {
            return cachedSslSocketFactory;
        }
        SSLContext sc = SSLContext.getInstance("TLS");
        sc.init(null, new TrustManager[]{new X509TrustManager() {
            @Override
            public void checkClientTrusted(X509Certificate[] chain, String authType) {}
            @Override
            public void checkServerTrusted(X509Certificate[] chain, String authType) throws CertificateException {
                if (chain == null || chain.length == 0) {
                    throw new CertificateException("Empty certificate chain");
                }
                chain[0].checkValidity();
                String fp = sha256Hex(chain[0].getEncoded());
                String pinned = (expectedFp != null && !expectedFp.isEmpty())
                        ? expectedFp
                        : getPinnedFpForHost(targetHost);
                if (pinned != null && !pinned.isEmpty()) {
                    if (!pinned.equalsIgnoreCase(fp)) {
                        throw new CertificateException("TLS fingerprint mismatch");
                    }
                } else if (isPrivateOrLoopbackHost(targetHost) && fp.length() == 64) {
                    savePinnedFpForHost(targetHost, fp, false);
                } else {
                    throw new CertificateException("Untrusted non-LAN TLS host");
                }
            }
            @Override
            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }
        }}, new java.security.SecureRandom());
        cachedSslSocketFactory = sc.getSocketFactory();
        cachedSslFp = key;
        return cachedSslSocketFactory;
    }

    private HttpURLConnection openDirectConnection(URL url) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) url.openConnection(Proxy.NO_PROXY);
        if (conn instanceof HttpsURLConnection) {
            HttpsURLConnection https = (HttpsURLConnection) conn;
            https.setSSLSocketFactory(getPinnedSslSocketFactory(getPinnedFpForHost(url.getHost()), url.getHost()));
            https.setHostnameVerifier(new HostnameVerifier() {
                @Override
                public boolean verify(String hostname, SSLSession session) {
                    return isPrivateOrLoopbackHost(hostname);
                }
            });
        }
        return conn;
    }

    private static String normalizeCmdEndpoint(String urlOrBase) {
        if (urlOrBase == null) return "";
        String clean = urlOrBase.trim();
        if (clean.isEmpty()) return "";
        while (clean.endsWith("/")) {
            clean = clean.substring(0, clean.length() - 1);
        }
        if (!clean.endsWith("/api/cmd")) {
            clean = clean + "/api/cmd";
        }
        return clean;
    }

    private void savePcPrefs(String baseUrl, String tok) {
        if (baseUrl == null || baseUrl.isEmpty() || tok == null || tok.isEmpty()) return;
        String clean = baseUrl.endsWith("/") ? baseUrl.substring(0, baseUrl.length() - 1) : baseUrl;
        lastCmdUrl = normalizeCmdEndpoint(clean);
        lastCmdToken = tok;
        try {
            getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                    .edit()
                    .putString(PREF_SERVER_URL, clean)
                    .putString(PREF_TOKEN, tok)
                    .apply();
        } catch (Exception ignored) {
        }
    }

    private String resolveBaseServerUrl(String urlOrEndpoint) {
        if (urlOrEndpoint == null || urlOrEndpoint.isEmpty()) return "";
        try {
            URL u = new URL(urlOrEndpoint);
            int port = u.getPort();
            return u.getProtocol() + "://" + u.getHost() + (port > 0 ? ":" + port : "");
        } catch (Exception ignored) {
            return "";
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleShareIntent(intent);
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        synchronized (flyMouseLifecycleLock) {
            if (isTabletDeviceInternal()) {
                flyMouseGen.incrementAndGet();
                flyMouseRunIntent = false;
                clearPendingFlyMouseDeltas();
                if (imuMouseTracker != null) {
                    imuMouseTracker.stop();
                }
            } else if (imuMouseTracker != null) {
                imuMouseTracker.setDisplayRotation(getCurrentDisplayRotation());
            }
        }
        applyImmersiveMode();
        if (webView != null) {
            webView.postDelayed(() -> {
                if (webView != null) {
                    webView.evaluateJavascript(
                            "window.__onViewportChange && window.__onViewportChange();window.__syncFlyEntryVisibility && window.__syncFlyEntryVisibility();",
                            null);
                }
            }, 80);
        }
    }

    private String resolveDisplayName(Uri uri) {
        String name = null;
        if ("content".equalsIgnoreCase(uri.getScheme())) {
            try (Cursor cursor = getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
                if (cursor != null && cursor.moveToFirst()) {
                    int idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                    if (idx >= 0) name = cursor.getString(idx);
                }
            } catch (Exception ignored) {
            }
        }
        if (name == null || name.trim().isEmpty()) {
            String seg = uri.getLastPathSegment();
            if (seg != null && !seg.trim().isEmpty()) {
                int slash = seg.lastIndexOf('/');
                name = slash >= 0 ? seg.substring(slash + 1) : seg;
            }
        }
        if (name == null || name.trim().isEmpty()) {
            name = "shared_" + System.currentTimeMillis() + ".bin";
        }
        return name.trim();
    }

    private void handleShareIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        List<Uri> uris = new ArrayList<>();
        if (Intent.ACTION_SEND.equals(action)) {
            Uri stream = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (stream != null) uris.add(stream);
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<Uri> list = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (list != null) {
                for (Uri u : list) {
                    if (u != null) uris.add(u);
                }
            }
        }
        if (uris.isEmpty()) return;

        final String base = resolveBaseServerUrl(lastCmdUrl);
        final String tok = lastCmdToken;
        if (base.isEmpty() || tok == null || tok.isEmpty() || !isAllowedLanHttpUrl(base)) {
            Toast.makeText(this, "请先打开 My Computer 配对电脑后再分享文件", Toast.LENGTH_LONG).show();
            return;
        }
        final List<Uri> batch = new ArrayList<>(uris);
        final StringBuilder summary = new StringBuilder();
        long totalBytes = 0;
        int shown = 0;
        for (Uri uri : batch) {
            String fname = resolveDisplayName(uri);
            long fsize = resolveDisplaySize(uri);
            if (fsize > 0) totalBytes += fsize;
            if (shown < 5) {
                summary.append("• ").append(fname);
                if (fsize >= 0) {
                    summary.append(" (").append(formatByteSize(fsize)).append(")");
                }
                summary.append("\n");
                shown++;
            }
        }
        if (batch.size() > 5) {
            summary.append("… 等共 ").append(batch.size()).append(" 个文件\n");
        }
        if (totalBytes > 0) {
            summary.append("\n合计大小：").append(formatByteSize(totalBytes));
        }
        final String dialogMsg = summary.toString().trim();
        runOnUiThread(() -> {
            if (isFinishing()) return;
            new AlertDialog.Builder(MainActivity.this)
                    .setTitle("确认发送到电脑？")
                    .setMessage(dialogMsg)
                    .setNegativeButton("取消", null)
                    .setPositiveButton("确认发送", (dialog, which) -> startSharedUploadBatch(base, tok, batch))
                    .show();
        });
    }

    private long resolveDisplaySize(Uri uri) {
        if (uri == null) return -1;
        Cursor cursor = null;
        try {
            cursor = getContentResolver().query(uri, new String[]{OpenableColumns.SIZE}, null, null, null);
            if (cursor != null && cursor.moveToFirst()) {
                int idx = cursor.getColumnIndex(OpenableColumns.SIZE);
                if (idx >= 0 && !cursor.isNull(idx)) {
                    return cursor.getLong(idx);
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (cursor != null) cursor.close();
        }
        return -1;
    }

    private static String formatByteSize(long bytes) {
        if (bytes < 0) return "未知大小";
        if (bytes < 1024) return bytes + " B";
        if (bytes < 1024 * 1024) return String.format(java.util.Locale.US, "%.1f KB", bytes / 1024.0);
        return String.format(java.util.Locale.US, "%.2f MB", bytes / (1024.0 * 1024.0));
    }

    private static int computeTransferReadTimeoutMs(long totalBytes) {
        long mb = Math.max(0L, totalBytes) / (1024L * 1024L);
        long ms = 60000L + mb * 4000L;
        if (ms < 60000L) ms = 60000L;
        if (ms > 600000L) ms = 600000L;
        return (int) ms;
    }

    private void notifyWebUploadProgress(final String text) {
        if (webView == null) return;
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "window.__onSharedUploadProgress && window.__onSharedUploadProgress(" + JSONObject.quote(text) + ")",
                        null);
            }
        });
    }

    private void startSharedUploadBatch(final String base, final String tok, final List<Uri> batch) {
        Toast.makeText(this, "正在发送 " + batch.size() + " 个文件到电脑...", Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            int okCount = 0;
            String lastName = "";
            String lastErr = "";
            int idx = 0;
            for (Uri uri : batch) {
                idx++;
                String fname = resolveDisplayName(uri);
                lastName = fname;
                String prefix = batch.size() > 1 ? ("[" + idx + "/" + batch.size() + "] ") : "";
                notifyWebUploadProgress(prefix + "准备上传: " + fname + "...");
                String err = uploadSharedUri(base, tok, uri, fname, prefix);
                if (err == null) {
                    okCount++;
                } else {
                    lastErr = err;
                }
            }
            final int fOk = okCount;
            final int fTotal = batch.size();
            final String fLast = lastName;
            final String fErr = lastErr;
            runOnUiThread(() -> {
                String msg;
                if (fOk == fTotal) {
                    msg = fTotal == 1 ? "已发送到电脑：" + fLast : "已发送 " + fOk + " 个文件到电脑";
                } else if (fOk == 0) {
                    msg = "发送失败：" + (fErr.isEmpty() ? fLast : fErr);
                } else {
                    msg = "发送完成：成功 " + fOk + "/" + fTotal + " 个" + (fErr.isEmpty() ? "" : "（" + fErr + "）");
                }
                Toast.makeText(MainActivity.this, msg, Toast.LENGTH_LONG).show();
                if (webView != null) {
                    String safeMsg = JSONObject.quote(msg);
                    webView.evaluateJavascript("window.__onSharedUpload && window.__onSharedUpload(" + safeMsg + "," + (fOk > 0) + ")", null);
                }
            });
        }, "SharedFileUploader").start();
    }

    private String uploadSharedUri(String baseUrl, String tok, Uri uri, String filename, String progressPrefix) {
        HttpURLConnection conn = null;
        try {
            String encName = URLEncoder.encode(filename, "UTF-8").replace("+", "%20");
            URL url = new URL(baseUrl + "/api/upload?name=" + encName);
            conn = openDirectConnection(url);
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(8000);
            conn.setDoOutput(true);
            conn.setRequestProperty("X-MyComputer-Token", tok);
            conn.setRequestProperty("X-Tablet-Token", tok);
            conn.setRequestProperty("Content-Type", "application/octet-stream");

            long knownLen = resolveDisplaySize(uri);
            if (knownLen > 0) {
                conn.setReadTimeout(computeTransferReadTimeoutMs(knownLen));
                conn.setFixedLengthStreamingMode(knownLen);
                long sent = 0;
                long lastReportMs = 0;
                int lastPct = -1;
                try (InputStream in = getContentResolver().openInputStream(uri);
                     OutputStream out = conn.getOutputStream()) {
                    if (in == null) {
                        return "无法读取文件: " + filename;
                    }
                    byte[] buf = new byte[262144];
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                        sent += n;
                        long now = System.currentTimeMillis();
                        int pct = (int) Math.min(100L, (sent * 100L) / knownLen);
                        if (pct >= 100 || (now - lastReportMs >= 250 && pct != lastPct)) {
                            lastReportMs = now;
                            lastPct = pct;
                            notifyWebUploadProgress(progressPrefix + "正在上传 " + filename + " (" + pct + "% · " + formatByteSize(sent) + "/" + formatByteSize(knownLen) + ")");
                        }
                    }
                    out.flush();
                }
                notifyWebUploadProgress(progressPrefix + "等待电脑写入确认: " + filename + "...");
            } else {
                File tmp = File.createTempFile("mc_share_", ".tmp", getCacheDir());
                try {
                    long totalLen = 0;
                    try (InputStream in = getContentResolver().openInputStream(uri);
                         OutputStream fos = new FileOutputStream(tmp)) {
                        if (in == null) {
                            return "无法读取文件: " + filename;
                        }
                        byte[] buf = new byte[262144];
                        int n;
                        while ((n = in.read(buf)) > 0) {
                            fos.write(buf, 0, n);
                            totalLen += n;
                        }
                    }
                    conn.setReadTimeout(computeTransferReadTimeoutMs(totalLen));
                    conn.setFixedLengthStreamingMode(totalLen);
                    long sent = 0;
                    long lastReportMs = 0;
                    int lastPct = -1;
                    try (InputStream fis = new java.io.FileInputStream(tmp);
                         OutputStream out = conn.getOutputStream()) {
                        byte[] buf = new byte[262144];
                        int n;
                        while ((n = fis.read(buf)) > 0) {
                            out.write(buf, 0, n);
                            sent += n;
                            long now = System.currentTimeMillis();
                            int pct = totalLen > 0 ? (int) ((sent * 100L) / totalLen) : 100;
                            if (pct >= 100 || (now - lastReportMs >= 250 && pct != lastPct)) {
                                lastReportMs = now;
                                lastPct = pct;
                                notifyWebUploadProgress(progressPrefix + "正在上传 " + filename + " (" + pct + "% · " + formatByteSize(sent) + "/" + formatByteSize(totalLen) + ")");
                            }
                        }
                        out.flush();
                    }
                    notifyWebUploadProgress(progressPrefix + "等待电脑写入确认: " + filename + "...");
                } finally {
                    if (tmp.exists()) tmp.delete();
                }
            }
            int code = conn.getResponseCode();
            if (code >= 200 && code < 300) {
                return null;
            }
            return "HTTP " + code + " (" + filename + ")";
        } catch (Exception e) {
            String em = e.getMessage();
            return (em != null && !em.trim().isEmpty()) ? em.trim() : e.getClass().getSimpleName();
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private void setupWebView(WebView wv) {
        WebSettings s = wv.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(false);
        s.setAllowFileAccessFromFileURLs(false);
        s.setAllowUniversalAccessFromFileURLs(false);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);

        wv.addJavascriptInterface(new NativeBridge(), "AndroidBridge");
        wv.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request != null ? request.getUrl() : null;
                String target = uri != null ? uri.toString() : "";
                return !ASSET_URL.equals(target);
            }

            @Override
            @SuppressWarnings("deprecation")
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return !ASSET_URL.equals(url);
            }

            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, SslError error) {
                try {
                    String errUrl = error != null ? error.getUrl() : "";
                    String host = "";
                    try { host = new URL(errUrl).getHost(); } catch (Exception ignored) {}
                    if (isPrivateOrLoopbackHost(host) && error != null && error.getCertificate() != null) {
                        byte[] encoded = null;
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                            X509Certificate x509 = error.getCertificate().getX509Certificate();
                            if (x509 != null) encoded = x509.getEncoded();
                        } else {
                            Bundle b = SslCertificate.saveState(error.getCertificate());
                            if (b != null) encoded = b.getByteArray("x509-certificate");
                        }
                        if (encoded != null) {
                            String fp = sha256Hex(encoded);
                            String errHost = "";
                            try {
                                if (error.getUrl() != null) errHost = new URL(error.getUrl()).getHost();
                            } catch (Exception ignored) {}
                            String hostFp = getPinnedFpForHost(errHost);
                            if (!hostFp.isEmpty() && hostFp.equalsIgnoreCase(fp)) {
                                handler.proceed();
                                return;
                            }
                            handler.cancel();
                            return;
                        }
                    }
                } catch (Exception ignored) {
                }
                handler.cancel();
            }
        });
        wv.setWebChromeClient(new TabletWebChromeClient());
        wv.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition, String mimeType, long contentLength) {
                if (url != null && (url.startsWith("http://") || url.startsWith("https://"))) {
                    String name = "download_" + System.currentTimeMillis() + ".bin";
                    String dlHost = "";
                    try {
                        Uri u = Uri.parse(url);
                        if (u.getHost() != null) dlHost = u.getHost();
                        String qName = u.getQueryParameter("name");
                        if (qName != null && !qName.trim().isEmpty()) {
                            name = qName.trim();
                        }
                    } catch (Exception ignored) {
                    }
                    String pairedHost = resolvePairedHost();
                    String tokToSend = (!pairedHost.isEmpty() && pairedHost.equalsIgnoreCase(dlHost)) ? lastCmdToken : "";
                    startNativeDownload(url, tokToSend, name);
                }
            }
        });
    }

    private class TabletWebChromeClient extends WebChromeClient {
        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
            if (fileCallback != null) {
                fileCallback.onReceiveValue(null);
            }
            fileCallback = callback;
            try {
                Intent intent = params.createIntent();
                startActivityForResult(intent, FILE_CHOOSER_REQ);
                return true;
            } catch (Exception e) {
                fileCallback = null;
                Toast.makeText(MainActivity.this, "无法打开文件选择器", Toast.LENGTH_SHORT).show();
                return false;
            }
        }

        @Override
        public void onPermissionRequest(final PermissionRequest request) {
            if (request == null) return;
            // Strictly Silent redline: only allow VIDEO capture (QR code scanner), never AUDIO.
            boolean wantsVideo = false;
            for (String r : request.getResources()) {
                if (PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(r)) {
                    wantsVideo = true;
                }
            }
            if (!wantsVideo) {
                request.deny();
                return;
            }
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                final PermissionRequest grantedReq = request;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        grantedReq.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                    }
                });
            } else {
                pendingWebPermRequest = request;
                requestPermissions(new String[]{Manifest.permission.CAMERA}, REQ_CAMERA_PERM);
            }
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        boolean granted = grantResults != null && grantResults.length > 0
                && grantResults[0] == PackageManager.PERMISSION_GRANTED;
        if (requestCode == REQ_CAMERA_PERM) {
            PermissionRequest req = pendingWebPermRequest;
            pendingWebPermRequest = null;
            if (req != null) {
                if (granted) {
                    req.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                } else {
                    req.deny();
                }
            }
        } else if (requestCode == REQ_BT_PERM && granted) {
            if (webView != null) {
                runOnUiThread(() -> webView.evaluateJavascript("window.__onBtPermGranted && window.__onBtPermGranted()", null));
            }
        }
    }

    private void applyImmersiveMode() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController ctrl = getWindow().getInsetsController();
            if (ctrl != null) {
                ctrl.hide(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
                ctrl.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                            | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_FULLSCREEN);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        synchronized (flyMouseLifecycleLock) {
            activityResumed = true;
        }
        startPcDiscovery();
        resumeFlyMouseIfNeeded();
    }

    @Override
    protected void onPause() {
        super.onPause();
        releaseHeldVolumeMouseButtons();
        stopPcDiscovery();
        synchronized (flyMouseLifecycleLock) {
            activityResumed = false;
            flyMouseGen.incrementAndGet();
            if (imuMouseTracker != null) {
                imuMouseTracker.stop();
            }
        }
        clearPendingFlyMouseDeltas();
        if (webView != null) {
            webView.evaluateJavascript("window.__onNativePause && window.__onNativePause()", null);
        }
        // Safety fallback: immediately prioritize release_all at head of queue when app backgrounds
        dispatchReleaseNow();
    }

    private void releaseHeldVolumeMouseButtons() {
        final boolean relL = volLeftHeld;
        final boolean relR = volRightHeld;
        volLeftHeld = false;
        volRightHeld = false;
        if (!relL && !relR) return;
        runOnUiThread(() -> {
            if (webView != null) {
                try {
                    if (relL) {
                        webView.evaluateJavascript("if(window.__onHardwareVolumeMouse){window.__onHardwareVolumeMouse('left','up');}", null);
                    }
                    if (relR) {
                        webView.evaluateJavascript("if(window.__onHardwareVolumeMouse){window.__onHardwareVolumeMouse('right','up');}", null);
                    }
                } catch (Exception ignored) {
                }
            }
        });
    }

    @Override
    public boolean dispatchKeyEvent(KeyEvent event) {
        if (volumeMouseMode && event != null) {
            int code = event.getKeyCode();
            if (code == KeyEvent.KEYCODE_VOLUME_DOWN || code == KeyEvent.KEYCODE_VOLUME_UP) {
                final String btn = (code == KeyEvent.KEYCODE_VOLUME_DOWN) ? "left" : "right";
                int action = event.getAction();
                if (action == KeyEvent.ACTION_DOWN) {
                    if (event.getRepeatCount() == 0) {
                        if (code == KeyEvent.KEYCODE_VOLUME_DOWN) {
                            volLeftHeld = true;
                        } else {
                            volRightHeld = true;
                        }
                        if (webView != null) {
                            webView.evaluateJavascript(
                                    "if(window.__onHardwareVolumeMouse){window.__onHardwareVolumeMouse('" + btn + "','down');}",
                                    null);
                        }
                    }
                    return true;
                } else if (action == KeyEvent.ACTION_UP) {
                    if (code == KeyEvent.KEYCODE_VOLUME_DOWN) {
                        volLeftHeld = false;
                    } else {
                        volRightHeld = false;
                    }
                    if (webView != null) {
                        webView.evaluateJavascript(
                                "if(window.__onHardwareVolumeMouse){window.__onHardwareVolumeMouse('" + btn + "','up');}",
                                null);
                    }
                    return true;
                }
                return true;
            }
        }
        return super.dispatchKeyEvent(event);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == NATIVE_UPLOAD_REQ) {
            if (resultCode == RESULT_OK && data != null) {
                List<Uri> uris = new ArrayList<>();
                ClipData clip = data.getClipData();
                if (clip != null && clip.getItemCount() > 0) {
                    for (int i = 0; i < clip.getItemCount(); i++) {
                        Uri u = clip.getItemAt(i).getUri();
                        if (u != null) uris.add(u);
                    }
                } else if (data.getData() != null) {
                    uris.add(data.getData());
                }
                if (!uris.isEmpty()) {
                    String upUrl = pendingNativeUploadUrl;
                    String upTok = pendingNativeUploadToken;
                    if (upUrl == null || upUrl.isEmpty() || upTok == null || upTok.isEmpty()) {
                        SharedPreferences sp = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
                        if (upUrl == null || upUrl.isEmpty()) upUrl = sp.getString(PREF_SERVER_URL, "");
                        if (upTok == null || upTok.isEmpty()) upTok = sp.getString(PREF_TOKEN, "");
                    }
                    if (upUrl != null && !upUrl.isEmpty() && upTok != null && !upTok.isEmpty()
                            && isAllowedLanHttpUrl(upUrl)) {
                        startSharedUploadBatch(upUrl, upTok, uris);
                    } else {
                        Toast.makeText(this, "请先配对局域网电脑后再上传文件", Toast.LENGTH_SHORT).show();
                        if (webView != null) {
                            webView.evaluateJavascript("window.__onSharedUpload && window.__onSharedUpload(\"\",false)", null);
                        }
                    }
                } else if (webView != null) {
                    webView.evaluateJavascript("window.__onSharedUpload && window.__onSharedUpload(\"\",false)", null);
                }
            } else if (webView != null) {
                webView.evaluateJavascript("window.__onSharedUpload && window.__onSharedUpload(\"\",false)", null);
            }
            pendingNativeUploadUrl = "";
            pendingNativeUploadToken = "";
            return;
        }
        if (requestCode == PHONE_UPLOAD_REQ) {
            if (resultCode == RESULT_OK && data != null) {
                List<Uri> uris = new ArrayList<>();
                ClipData clip = data.getClipData();
                if (clip != null && clip.getItemCount() > 0) {
                    for (int i = 0; i < clip.getItemCount(); i++) {
                        Uri u = clip.getItemAt(i).getUri();
                        if (u != null) uris.add(u);
                    }
                } else if (data.getData() != null) {
                    uris.add(data.getData());
                }
                if (!uris.isEmpty()) {
                    startPhoneDirectUploadBatch(uris);
                }
            }
            return;
        }
        if (requestCode == FILE_CHOOSER_REQ && fileCallback != null) {
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                ClipData clip = data.getClipData();
                if (clip != null && clip.getItemCount() > 0) {
                    results = new Uri[clip.getItemCount()];
                    for (int i = 0; i < clip.getItemCount(); i++) {
                        results[i] = clip.getItemAt(i).getUri();
                    }
                } else if (data.getData() != null) {
                    results = new Uri[]{ data.getData() };
                }
            }
            fileCallback.onReceiveValue(results);
            fileCallback = null;
        }
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            applyImmersiveMode();
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null) {
            webView.evaluateJavascript("window.__onNativeBack ? window.__onNativeBack() : false", value -> {
                if (!"true".equals(value)) {
                    runOnUiThread(() -> MainActivity.super.onBackPressed());
                }
            });
        } else {
            super.onBackPressed();
        }
    }

    @Override
    protected void onDestroy() {
        ImuMouseTracker toShutdown;
        synchronized (flyMouseLifecycleLock) {
            activityDestroyed = true;
            toShutdown = imuMouseTracker;
            imuMouseTracker = null;
        }
        if (toShutdown != null) {
            toShutdown.shutdown();
        }
        clearPendingFlyMouseDeltas();
        TabletPointerReceiver r = TabletPointerReceiver.getInstanceOrNull();
        if (r != null) {
            r.clearStatusListener(phoneStatusListener);
        }
        cmdWorkerRunning = false;
        synchronized (cmdQueueLock) {
            cmdQueue.clear();
            cmdQueueLock.notifyAll();
        }
        if (cmdWorkerThread != null) {
            cmdWorkerThread.interrupt();
            try {
                cmdWorkerThread.join(300);
            } catch (InterruptedException ignored) {
            }
        }
        final String relUrl = normalizeCmdEndpoint(lastCmdUrl);
        final String relTok = lastCmdToken;
        if (!relUrl.isEmpty() && relTok != null && !relTok.isEmpty()) {
            Thread flushThread = new Thread(() -> executeHttpCmd(
                    new CmdTask(relUrl, relTok, "{\"type\":\"release_all\"}", false, true, 0, 0)),
                    "TabletReleaseFlush");
            flushThread.start();
            try {
                flushThread.join(600);
            } catch (InterruptedException ignored) {
            }
        }
        stopPcDiscovery();
        closeBluetoothSpp(false);
        btSendPool.shutdownNow();
        nativeFetchPool.shutdownNow();
        hmCmdPool.shutdownNow();
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private void notifyCmdResult(final int statusCode, final boolean uipiBlocked, final String errMsg) {
        if (webView == null) return;
        final String quotedErr = JSONObject.quote(errMsg == null ? "" : errMsg);
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "window.__onNativeCmdResult && window.__onNativeCmdResult("
                                + statusCode + "," + (uipiBlocked ? "true" : "false") + "," + quotedErr + ")",
                        null);
            }
        });
    }

    private static String serializeCmdTask(final CmdTask task) {
        return task.isMove
                ? ("{\"type\":\"move\",\"dx\":" + Math.round(task.dx) + ",\"dy\":" + Math.round(task.dy) + "}")
                : task.body;
    }

    private void startCmdWorker() {
        cmdWorkerThread = new Thread(new Runnable() {
            @Override
            public void run() {
                while (cmdWorkerRunning) {
                    CmdTask task = null;
                    synchronized (cmdQueueLock) {
                        while (cmdQueue.isEmpty() && cmdWorkerRunning) {
                            try {
                                cmdQueueLock.wait();
                            } catch (InterruptedException e) {
                                if (!cmdWorkerRunning) return;
                            }
                        }
                        if (!cmdWorkerRunning) return;
                        CmdTask first = cmdQueue.pollFirst();
                        if (first != null) {
                            String firstBody = serializeCmdTask(first);
                            boolean firstIsBatch = firstBody != null && firstBody.trim().startsWith("{\"cmds\":");
                            if (!firstIsBatch && !cmdQueue.isEmpty()) {
                                StringBuilder batchSb = null;
                                int batchCount = 1;
                                while (batchCount < 8 && !cmdQueue.isEmpty()) {
                                    CmdTask next = cmdQueue.peekFirst();
                                    if (next == null || !first.url.equals(next.url) || !first.token.equals(next.token)) {
                                        break;
                                    }
                                    String nextBody = serializeCmdTask(next);
                                    if (nextBody == null || nextBody.trim().startsWith("{\"cmds\":")) {
                                        break;
                                    }
                                    cmdQueue.pollFirst();
                                    if (batchSb == null) {
                                        batchSb = new StringBuilder(256);
                                        batchSb.append("{\"cmds\":[").append(firstBody);
                                    }
                                    batchSb.append(',').append(nextBody);
                                    batchCount++;
                                }
                                if (batchSb != null) {
                                    batchSb.append("]}");
                                    task = new CmdTask(first.url, first.token, batchSb.toString(), false, true, 0, 0);
                                } else {
                                    task = first;
                                }
                            } else {
                                task = first;
                            }
                        }
                    }
                    if (task != null) {
                        executeHttpCmd(task);
                    }
                }
            }
        }, "TabletCmdWorker");
        cmdWorkerThread.setDaemon(true);
        cmdWorkerThread.start();
    }

    private void executeHttpCmd(final CmdTask task) {
        final String bodyToSend = serializeCmdTask(task);
        final byte[] payload = bodyToSend.getBytes(StandardCharsets.UTF_8);
        // Never retry non-idempotent move/click/mouse_btn batches on timeout (avoids double-move/double-click)
        final boolean nonIdempotent = task.isMove
                || bodyToSend.contains("\"type\":\"move\"")
                || bodyToSend.contains("\"type\":\"mouse_btn\"")
                || bodyToSend.contains("\"type\":\"click\"");
        final int maxAttempts = nonIdempotent ? 1 : 2;
        for (int attempt = 1; attempt <= maxAttempts; attempt++) {
            HttpURLConnection conn = null;
            try {
                URL url = new URL(task.url);
                conn = openDirectConnection(url);
                conn.setInstanceFollowRedirects(false);
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(1200);
                conn.setReadTimeout(1500);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                conn.setRequestProperty("X-Tablet-Token", task.token);
                conn.setRequestProperty("Connection", "keep-alive");

                conn.setFixedLengthStreamingMode(payload.length);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(payload);
                    os.flush();
                }

                int code = conn.getResponseCode();
                InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
                StringBuilder sb = new StringBuilder();
                if (is != null) {
                    try (BufferedReader br = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8))) {
                        String line;
                        while ((line = br.readLine()) != null) {
                            sb.append(line);
                        }
                    }
                }
                // Note: Do NOT call conn.disconnect() on normal completion so HttpURLConnection
                // returns the socket to the HTTP/1.1 Keep-Alive connection pool.
                String body = sb.toString();
                boolean uipiBlocked = body.contains("\"uipiBlocked\":true") || body.contains("\"uipiBlocked\": true");
                if (code == 401 || code == 403 || uipiBlocked) {
                    lastCmdFailed = true;
                    notifyCmdResult(code, uipiBlocked, "");
                } else if (code >= 200 && code < 300) {
                    if (lastCmdFailed) {
                        lastCmdFailed = false;
                        notifyCmdResult(200, false, "");
                    }
                } else {
                    lastCmdFailed = true;
                    notifyCmdResult(code, false, "HTTP " + code);
                }
                return;
            } catch (Exception e) {
                if (conn != null) {
                    conn.disconnect();
                }
                boolean transientNet = (e instanceof java.io.EOFException)
                        || (e instanceof java.net.SocketException)
                        || (e instanceof java.net.SocketTimeoutException);
                if (attempt < maxAttempts && transientNet) {
                    continue;
                }
                lastCmdFailed = true;
                notifyCmdResult(0, false, e.getClass().getSimpleName());
                return;
            }
        }
    }

    private boolean isSingleCmdCritical(JSONObject obj) {
        if (obj == null) return false;
        String t = obj.optString("type", "");
        if ("release_all".equals(t) || "key_up".equals(t)) return true;
        if ("mouse_btn".equals(t) && "up".equals(obj.optString("state", ""))) return true;
        if ("gamepad".equals(t)) {
            if ("up".equals(obj.optString("state", ""))) return true;
            if (obj.optBoolean("reset", false) || obj.optBoolean("disconnect", false)) return true;
            if (obj.has("lt") && obj.optDouble("lt", 1.0) == 0.0) return true;
            if (obj.has("rt") && obj.optDouble("rt", 1.0) == 0.0) return true;
            if ((obj.has("lx") && obj.optDouble("lx", 1.0) == 0.0)
                    || (obj.has("ly") && obj.optDouble("ly", 1.0) == 0.0)
                    || (obj.has("rx") && obj.optDouble("rx", 1.0) == 0.0)
                    || (obj.has("ry") && obj.optDouble("ry", 1.0) == 0.0)) {
                return true;
            }
        }
        return false;
    }

    private void dispatchReleaseNow() {
        final String relUrl = normalizeCmdEndpoint(lastCmdUrl);
        final String relTok = lastCmdToken;
        if (relUrl.isEmpty() || relTok == null || relTok.isEmpty()) {
            return;
        }
        synchronized (cmdQueueLock) {
            Iterator<CmdTask> it = cmdQueue.iterator();
            while (it.hasNext()) {
                if (!it.next().isCritical) {
                    it.remove();
                }
            }
            cmdQueue.addFirst(new CmdTask(relUrl, relTok, "{\"type\":\"release_all\"}", false, true, 0, 0));
            cmdQueueLock.notifyAll();
        }
    }

    private void startNativeDownload(final String fileUrl, final String token, final String filename) {
        if (!isAllowedLanHttpUrl(fileUrl)) return;
        String cleaned = (filename == null ? "" : filename)
                .replaceAll("[\\x00-\\x1F\\x7F]", "")
                .replaceAll("[\\\\/:*?\"<>|]", "_")
                .replace("..", "_")
                .trim();
        while (cleaned.startsWith(".") || cleaned.endsWith(".") || cleaned.endsWith(" ")) {
            cleaned = cleaned.replaceAll("^\\.+|[.\\s]+$", "");
        }
        final String safeName = cleaned.isEmpty()
                ? ("download_" + System.currentTimeMillis() + ".bin")
                : cleaned;
        runOnUiThread(() -> Toast.makeText(MainActivity.this, "开始下载: " + safeName, Toast.LENGTH_SHORT).show());
        new Thread(() -> {
            HttpURLConnection conn = null;
            Uri insertedUri = null;
            File outFile = null;
            try {
                URL url = new URL(fileUrl);
                conn = openDirectConnection(url);
                conn.setInstanceFollowRedirects(false);
                conn.setRequestMethod("GET");
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(120000);
                if (token != null && !token.isEmpty()) {
                    conn.setRequestProperty("X-Tablet-Token", token);
                }
                int code = conn.getResponseCode();
                if (code != 200) {
                    runOnUiThread(() -> Toast.makeText(MainActivity.this, "下载失败 (HTTP " + code + ")", Toast.LENGTH_SHORT).show());
                    return;
                }
                long expected = conn.getContentLengthLong();
                long got = 0;
                try (InputStream is = conn.getInputStream()) {
                    OutputStream os;
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        ContentValues cv = new ContentValues();
                        cv.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
                        cv.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/MyComputer");
                        cv.put(MediaStore.Downloads.IS_PENDING, 1);
                        ContentResolver cr = getContentResolver();
                        insertedUri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                        if (insertedUri == null) throw new Exception("MediaStore insert failed");
                        os = cr.openOutputStream(insertedUri);
                    } else {
                        File dir;
                        boolean canWritePublic = (checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE)
                                == android.content.pm.PackageManager.PERMISSION_GRANTED);
                        if (canWritePublic) {
                            dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "MyComputer");
                        } else {
                            File appDl = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                            dir = new File(appDl != null ? appDl : getFilesDir(), "MyComputer");
                        }
                        if (!dir.exists()) dir.mkdirs();
                        outFile = new File(dir, safeName);
                        String canonDir = dir.getCanonicalPath();
                        String canonOut = outFile.getCanonicalPath();
                        if (!canonOut.startsWith(canonDir + File.separator)) {
                            throw new SecurityException("invalid download path");
                        }
                        os = new FileOutputStream(outFile);
                    }
                    if (os == null) throw new Exception("OutputStream unavailable");
                    try (OutputStream out = os) {
                        byte[] buf = new byte[262144];
                        int n;
                        while ((n = is.read(buf)) > 0) {
                            out.write(buf, 0, n);
                            got += n;
                        }
                        out.flush();
                    }
                }
                if (expected > 0 && got != expected) {
                    throw new Exception("incomplete download (" + got + "/" + expected + ")");
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && insertedUri != null) {
                    ContentValues done = new ContentValues();
                    done.put(MediaStore.Downloads.IS_PENDING, 0);
                    getContentResolver().update(insertedUri, done, null, null);
                }
                runOnUiThread(() -> Toast.makeText(MainActivity.this, "已保存到 Downloads/MyComputer/" + safeName, Toast.LENGTH_LONG).show());
            } catch (Exception e) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && insertedUri != null) {
                    try {
                        getContentResolver().delete(insertedUri, null, null);
                    } catch (Exception ignored) {
                    }
                } else if (outFile != null && outFile.exists()) {
                    outFile.delete();
                }
                runOnUiThread(() -> Toast.makeText(MainActivity.this, "下载失败: " + e.getMessage(), Toast.LENGTH_SHORT).show());
            } finally {
                if (conn != null) conn.disconnect();
            }
        }, "TabletFileDownloader").start();
    }

    private void dispatchNativeCmd(final String targetUrl, final String token, final String jsonBody) {
        final String cmdUrl = normalizeCmdEndpoint(targetUrl);
        if (!isAllowedLanHttpUrl(cmdUrl) || token == null || token.isEmpty() || jsonBody == null) {
            return;
        }
        lastCmdUrl = cmdUrl;
        lastCmdToken = token;

        boolean isMove = false;
        boolean isCritical = false;
        double dx = 0, dy = 0;
        try {
            JSONObject obj = new JSONObject(jsonBody);
            String t = obj.optString("type", "");
            if ("move".equals(t)) {
                isMove = true;
                dx = obj.optDouble("dx", 0);
                dy = obj.optDouble("dy", 0);
            } else if (isSingleCmdCritical(obj)) {
                isCritical = true;
            } else if (obj.has("cmds")) {
                JSONArray arr = obj.optJSONArray("cmds");
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        if (isSingleCmdCritical(arr.optJSONObject(i))) {
                            isCritical = true;
                            break;
                        }
                    }
                }
            }
        } catch (Exception ignored) {
        }

        synchronized (cmdQueueLock) {
            if (isMove && !cmdQueue.isEmpty()) {
                CmdTask tail = cmdQueue.peekLast();
                if (tail != null && tail.isMove && tail.url.equals(cmdUrl) && tail.token.equals(token)
                        && Math.abs(tail.dx + dx) <= 2000.0 && Math.abs(tail.dy + dy) <= 2000.0) {
                    tail.dx += dx;
                    tail.dy += dy;
                    return;
                }
            }
            if (cmdQueue.size() >= CMD_QUEUE_MAX) {
                boolean dropped = false;
                Iterator<CmdTask> it = cmdQueue.iterator();
                while (it.hasNext()) {
                    CmdTask item = it.next();
                    if (!item.isCritical) {
                        it.remove();
                        dropped = true;
                        break;
                    }
                }
                if (!dropped && !isCritical) {
                    return;
                }
            }
            cmdQueue.addLast(new CmdTask(cmdUrl, token, jsonBody, isMove, isCritical, dx, dy));
            cmdQueueLock.notifyAll();
        }
    }

    private void startPcDiscovery() {
        if (discoveryRunning) return;
        discoveryRunning = true;
        discoveryThread = new Thread(() -> {
            DatagramSocket sock = null;
            try {
                sock = new DatagramSocket(null);
                sock.setReuseAddress(true);
                sock.setBroadcast(true);
                sock.bind(new InetSocketAddress(PC_DISCOVERY_PORT));
                sock.setSoTimeout(3000);
                discoverySocket = sock;
                sendDiscoveryProbe();
                byte[] buf = new byte[2048];
                while (discoveryRunning) {
                    DatagramPacket pkt = new DatagramPacket(buf, buf.length);
                    try {
                        sock.receive(pkt);
                        String raw = new String(pkt.getData(), pkt.getOffset(), pkt.getLength(), StandardCharsets.UTF_8).trim();
                        if (!raw.startsWith("{")) continue;
                        JSONObject obj = new JSONObject(raw);
                        if (!"mycomputer_pc".equals(obj.optString("service", ""))) continue;
                        String host = obj.optString("host", "").trim();
                        if (host.isEmpty() && pkt.getAddress() != null) {
                            host = pkt.getAddress().getHostAddress();
                        }
                        int port = obj.optInt("port", 19801);
                        String url = "http://" + host + ":" + port;
                        if (!isAllowedLanHttpUrl(url)) continue;
                        String version = obj.optString("version", "");
                        int proto = obj.optInt("proto", 1);
                        boolean verified = false;
                        if (proto >= 2) {
                            String auth = obj.optString("auth", "").toLowerCase(java.util.Locale.US);
                            String sig = obj.optString("sig", "").toLowerCase(java.util.Locale.US);
                            String nonce = obj.optString("nonce", "");
                            long ts = obj.optLong("ts", 0L);
                            long nowS = System.currentTimeMillis() / 1000L;
                            if (!"hmac-sha256".equals(auth) || sig.length() != 64 || nonce.isEmpty() || Math.abs(nowS - ts) > 300L) {
                                continue;
                            }
                            String canonical = "v2|mycomputer_pc|" + version + "|" + host + "|" + port + "|" + ts + "|" + nonce;
                            if (!verifyDiscoveryHmac(canonical, sig)) {
                                continue;
                            }
                            verified = true;
                        }
                        String pcName = obj.optString("pcName", "Windows PC").trim();
                        if (pcName.isEmpty()) pcName = "Windows PC";
                        JSONObject item = new JSONObject();
                        item.put("pcName", pcName);
                        item.put("host", host);
                        item.put("port", port);
                        item.put("url", url);
                        item.put("version", version);
                        item.put("proto", proto);
                        item.put("verified", verified);
                        item.put("seenAt", System.currentTimeMillis());
                        discoveredPcs.put(host + ":" + port, item);
                        pushDiscoveredPcsToWeb();
                    } catch (java.net.SocketTimeoutException ignored) {
                    } catch (Exception ignored) {
                    }
                }
            } catch (Exception ignored) {
            } finally {
                if (sock != null && !sock.isClosed()) {
                    try { sock.close(); } catch (Exception ignored) {}
                }
                if (discoverySocket == sock) {
                    discoverySocket = null;
                }
            }
        }, "PcDiscoveryListener");
        discoveryThread.setDaemon(true);
        discoveryThread.start();
    }

    private void stopPcDiscovery() {
        discoveryRunning = false;
        DatagramSocket sock = discoverySocket;
        if (sock != null) {
            try { sock.close(); } catch (Exception ignored) {}
            discoverySocket = null;
        }
        if (discoveryThread != null) {
            discoveryThread.interrupt();
            discoveryThread = null;
        }
    }

    private static boolean verifyDiscoveryHmac(String canonical, String sigHex) {
        try {
            javax.crypto.Mac mac = javax.crypto.Mac.getInstance("HmacSHA256");
            javax.crypto.spec.SecretKeySpec ks = new javax.crypto.spec.SecretKeySpec(
                    "pivotlink-discovery-v2".getBytes(StandardCharsets.UTF_8), "HmacSHA256");
            mac.init(ks);
            byte[] digest = mac.doFinal(canonical.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder(64);
            for (byte b : digest) {
                sb.append(String.format(java.util.Locale.US, "%02x", b & 0xff));
            }
            return java.security.MessageDigest.isEqual(
                    sb.toString().getBytes(StandardCharsets.UTF_8),
                    sigHex.getBytes(StandardCharsets.UTF_8));
        } catch (Exception ignored) {
            return false;
        }
    }

    private void sendDiscoveryProbe() {
        try {
            String nonce = java.util.UUID.randomUUID().toString().replace("-", "").substring(0, 16);
            byte[] payload = ("MYCOMPUTER_DISCOVER_V2 " + nonce).getBytes(StandardCharsets.UTF_8);
            DatagramPacket pkt = new DatagramPacket(
                    payload,
                    payload.length,
                    InetAddress.getByName("255.255.255.255"),
                    PC_DISCOVERY_PORT
            );
            DatagramSocket sock = discoverySocket;
            if (sock != null && !sock.isClosed()) {
                sock.send(pkt);
            } else {
                try (DatagramSocket tmp = new DatagramSocket()) {
                    tmp.setBroadcast(true);
                    tmp.send(pkt);
                }
            }
        } catch (Exception ignored) {
        }
    }

    private String getDiscoveredPcsJson() {
        long now = System.currentTimeMillis();
        JSONArray arr = new JSONArray();
        Iterator<Map.Entry<String, JSONObject>> it = discoveredPcs.entrySet().iterator();
        while (it.hasNext()) {
            Map.Entry<String, JSONObject> entry = it.next();
            JSONObject obj = entry.getValue();
            if (now - obj.optLong("seenAt", 0) > 60000) {
                it.remove();
            } else {
                arr.put(obj);
            }
        }
        return arr.toString();
    }

    private void pushDiscoveredPcsToWeb() {
        if (webView == null) return;
        final String json = getDiscoveredPcsJson();
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "window.__onDiscoveredPcs && window.__onDiscoveredPcs(" + json + ")",
                        null
                );
            }
        });
    }

    private boolean hasBluetoothConnectPerm() {
        if (Build.VERSION.SDK_INT >= 31) {
            return checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED;
        }
        return true;
    }

    private BluetoothAdapter getBluetoothAdapterSafe() {
        try {
            BluetoothManager bm = (BluetoothManager) getSystemService(Context.BLUETOOTH_SERVICE);
            return bm != null ? bm.getAdapter() : BluetoothAdapter.getDefaultAdapter();
        } catch (Exception ignored) {
            return null;
        }
    }

    private void notifyBtState(final boolean connected, final String name, final String address, final String error) {
        notifyBtState(connected, name, address, error, "");
    }

    private void notifyBtState(final boolean connected, final String name, final String address, final String error, final String issuedToken) {
        if (webView == null) return;
        try {
            JSONObject obj = new JSONObject();
            obj.put("connected", connected);
            obj.put("name", name != null ? name : "");
            obj.put("address", address != null ? address : "");
            obj.put("error", error != null ? error : "");
            if (issuedToken != null && !issuedToken.isEmpty()) {
                obj.put("token", issuedToken);
            }
            final String jsArg = JSONObject.quote(obj.toString());
            runOnUiThread(() -> {
                if (webView != null) {
                    webView.evaluateJavascript("window.__onBtState && window.__onBtState(" + jsArg + ")", null);
                }
            });
        } catch (Exception ignored) {
        }
    }

    private void closeBluetoothSpp(boolean notify) {
        BluetoothSocket sock;
        BluetoothSocket pend;
        synchronized (btLock) {
            btConnected = false;
            sock = btSocket;
            btSocket = null;
            pend = pendingBtSocket;
            pendingBtSocket = null;
            btOut = null;
            btDeviceName = "";
            btDeviceAddress = "";
        }
        btConnecting.set(false);
        if (pend != null && pend != sock) {
            try { pend.close(); } catch (Exception ignored) {}
        }
        if (sock != null) {
            try { sock.close(); } catch (Exception ignored) {}
        }
        if (notify) {
            notifyBtState(false, "", "", "");
        }
    }

    private void connectBluetoothSpp(final String address, final String token) {
        if (address == null || address.trim().isEmpty()) {
            notifyBtState(false, "", "", "蓝牙地址无效");
            return;
        }
        if (!hasBluetoothConnectPerm()) {
            if (Build.VERSION.SDK_INT >= 31) {
                requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, REQ_BT_PERM);
            }
            notifyBtState(false, "", "", "请先授予「附近设备 / 蓝牙」权限");
            return;
        }
        if (!btConnecting.compareAndSet(false, true)) {
            return;
        }
        new Thread(() -> {
            closeBluetoothSpp(false);
            btConnecting.set(true);
            BluetoothSocket sock = null;
            try {
                BluetoothAdapter adapter = getBluetoothAdapterSafe();
                if (adapter == null || !adapter.isEnabled()) {
                    notifyBtState(false, "", "", "请先打开系统蓝牙开关");
                    return;
                }
                BluetoothDevice dev = adapter.getRemoteDevice(address.trim());
                final String devName = (dev.getName() != null && !dev.getName().isEmpty()) ? dev.getName() : address.trim();
                try {
                    sock = dev.createRfcommSocketToServiceRecord(SPP_UUID);
                    pendingBtSocket = sock;
                    sock.connect();
                } catch (Exception primaryErr) {
                    if (sock != null) {
                        try { sock.close(); } catch (Exception ignored) {}
                    }
                    if (isDestroyed() || isFinishing()) {
                        return;
                    }
                    try {
                        sock = dev.createInsecureRfcommSocketToServiceRecord(SPP_UUID);
                        pendingBtSocket = sock;
                        sock.connect();
                    } catch (Exception secondaryErr) {
                        if (sock != null) {
                            try { sock.close(); } catch (Exception ignored) {}
                        }
                        if (isDestroyed() || isFinishing()) {
                            return;
                        }
                        // Fallback to common PC SPP RFCOMM channels when SDP cache lags
                        int[] fallbackChannels = new int[] { 4, 5, 6, 3, 1 };
                        Exception lastFallbackErr = null;
                        for (int ch : fallbackChannels) {
                            if (isDestroyed() || isFinishing()) {
                                return;
                            }
                            BluetoothSocket cand = null;
                            try {
                                cand = (BluetoothSocket) dev.getClass()
                                        .getMethod("createRfcommSocket", int.class)
                                        .invoke(dev, ch);
                                if (cand == null) {
                                    continue;
                                }
                                pendingBtSocket = cand;
                                cand.connect();
                                sock = cand;
                                lastFallbackErr = null;
                                break;
                            } catch (Exception fallbackErr) {
                                lastFallbackErr = fallbackErr;
                                if (cand != null) {
                                    try { cand.close(); } catch (Exception ignored) {}
                                }
                                pendingBtSocket = null;
                            }
                        }
                        if (sock == null) {
                            throw (lastFallbackErr != null ? lastFallbackErr : new Exception("蓝牙 RFCOMM 通道连接失败"));
                        }
                    }
                }
                if (isDestroyed() || isFinishing()) {
                    try { sock.close(); } catch (Exception ignored) {}
                    return;
                }
                OutputStream out = sock.getOutputStream();
                InputStream in = sock.getInputStream();
                JSONObject handshake = new JSONObject();
                if (token != null && token.startsWith("PIN:")) {
                    handshake.put("type", "pair");
                    handshake.put("pin", token.substring(4).trim());
                    handshake.put("deviceName", Build.MODEL != null && !Build.MODEL.isEmpty() ? Build.MODEL : "Android");
                    handshake.put("deviceType", "phone");
                } else {
                    handshake.put("token", token != null ? token : "");
                    handshake.put("type", "ping");
                }
                byte[] pingBytes = (handshake.toString() + "\n").getBytes(StandardCharsets.UTF_8);
                out.write(pingBytes);
                out.flush();

                BufferedReader br = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
                final java.util.concurrent.atomic.AtomicBoolean handshakeDone = new java.util.concurrent.atomic.AtomicBoolean(false);
                final BluetoothSocket hsSock = sock;
                Thread hsWatchdog = new Thread(() -> {
                    try {
                        Thread.sleep(5000);
                        if (!handshakeDone.get()) {
                            try { hsSock.close(); } catch (Exception ignored) {}
                        }
                    } catch (InterruptedException ignored) {}
                }, "BtSppHandshakeWatchdog");
                hsWatchdog.setDaemon(true);
                hsWatchdog.start();
                String firstLine;
                try {
                    firstLine = br.readLine();
                } finally {
                    handshakeDone.set(true);
                    hsWatchdog.interrupt();
                }
                if (firstLine == null) {
                    throw new Exception("电脑端蓝牙通道握手超时或未响应");
                }
                JSONObject resp = new JSONObject(firstLine);
                if (!resp.optBoolean("ok", false)) {
                    String err = resp.optString("error", "认证失败");
                    if ("invalid_pin".equals(err)) {
                        throw new Exception("配对码错误，请核对电脑端 6 位配对码");
                    } else if ("pair_rate_limited".equals(err)) {
                        throw new Exception("配对尝试过多，请稍后再试");
                    }
                    throw new Exception("unauthorized".equals(err) ? "设备未配对或凭证无效，请输入电脑端 6 位配对码完成蓝牙配对" : err);
                }
                String pcName = resp.optString("pcName", devName);
                String issuedToken = resp.optString("token", "");
                synchronized (btLock) {
                    pendingBtSocket = null;
                    btSocket = sock;
                    btOut = out;
                    btConnected = true;
                    btDeviceName = pcName;
                    btDeviceAddress = address.trim();
                }
                btConnecting.set(false);
                notifyBtState(true, pcName, address.trim(), "", issuedToken);

                // Reader loop for responses (e.g. clipboard_get)
                String line;
                while (btConnected && (line = br.readLine()) != null) {
                    final String msg = line;
                    runOnUiThread(() -> {
                        if (webView != null) {
                            webView.evaluateJavascript("window.__onBtMessage && window.__onBtMessage(" + JSONObject.quote(msg) + ")", null);
                        }
                    });
                }
            } catch (Exception e) {
                if (sock != null) {
                    try { sock.close(); } catch (Exception ignored) {}
                }
                pendingBtSocket = null;
                btConnecting.set(false);
                notifyBtState(false, "", "", e.getMessage() != null ? e.getMessage() : "蓝牙连接失败");
                return;
            }
            btConnecting.set(false);
            closeBluetoothSpp(true);
        }, "BtSppClient").start();
    }

    private class NativeBridge {
        @JavascriptInterface
        public void sendCmd(final String targetUrl, final String token, final String jsonBody) {
            dispatchNativeCmd(targetUrl, token, jsonBody);
        }

        @JavascriptInterface
        public void downloadFile(final String fileUrl, final String token, final String filename) {
            startNativeDownload(fileUrl, token, filename);
        }

        @JavascriptInterface
        public void uploadFilesNative(final String serverUrl, final String token, final boolean imagesOnly) {
            if (!isAllowedLanHttpUrl(serverUrl) || token == null || token.trim().isEmpty()) {
                runOnUiThread(() -> Toast.makeText(MainActivity.this, "请先配对局域网电脑后再上传文件", Toast.LENGTH_SHORT).show());
                return;
            }
            pendingNativeUploadUrl = serverUrl.trim();
            pendingNativeUploadToken = token.trim();
            runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType(imagesOnly ? "image/*" : "*/*");
                    intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                    startActivityForResult(Intent.createChooser(intent, imagesOnly ? "选择图片发送到电脑" : "选择文件发送到电脑"), NATIVE_UPLOAD_REQ);
                } catch (Exception e) {
                    pendingNativeUploadUrl = "";
                    pendingNativeUploadToken = "";
                    Toast.makeText(MainActivity.this, "无法打开文件选择器", Toast.LENGTH_SHORT).show();
                }
            });
        }

        @JavascriptInterface
        public String getDeviceModel() {
            String m = Build.MODEL;
            return (m != null && !m.trim().isEmpty()) ? m.trim() : "Android 平板";
        }

        @JavascriptInterface
        public String getDiscoveredPcs() {
            return getDiscoveredPcsJson();
        }

        @JavascriptInterface
        public void scanPcs() {
            new Thread(MainActivity.this::sendDiscoveryProbe, "PcScanProbe").start();
        }

        @JavascriptInterface
        public void setPairedPc(final String serverUrl, final String tok) {
            savePcPrefs(serverUrl, tok);
        }

        @JavascriptInterface
        public void setVolumeMouseMode(final boolean enabled) {
            runOnUiThread(() -> {
                volumeMouseMode = enabled;
                if (!enabled) {
                    releaseHeldVolumeMouseButtons();
                }
            });
        }

        @JavascriptInterface
        public boolean isTabletDevice() {
            return isTabletDeviceInternal();
        }

        @JavascriptInterface
        public boolean hasFlyMouseSensors() {
            return hasFlyMouseSensorsInternal();
        }

        @JavascriptInterface
        public String startFlyMouse(final String mode) {
            synchronized (flyMouseLifecycleLock) {
                if (isTabletDeviceInternal()) {
                    return "平板设备不提供飞鼠模式";
                }
                if (!hasFlyMouseSensorsInternal()) {
                    return "当前设备缺少加速度计或陀螺仪传感器";
                }
                if (!activityResumed || activityDestroyed) {
                    flyMouseRunIntent = false;
                    return "页面不在前台";
                }
                flyMouseGen.incrementAndGet();
                ImuMouseTracker tracker = getOrCreateImuMouseTracker();
                if (tracker == null) {
                    return "页面已关闭";
                }
                tracker.setDisplayRotation(getCurrentDisplayRotation());
                tracker.setDpiScale(flyMouseDpi);
                tracker.setInvertAxes(flyMouseInvert);
                final String normMode = "accel".equals(mode) ? "accel" : "gyro";
                flyMouseMode = normMode;
                String error = tracker.start(normMode);
                flyMouseRunIntent = error == null || error.isEmpty();
                return error == null ? "" : error;
            }
        }

        @JavascriptInterface
        public void stopFlyMouse() {
            synchronized (flyMouseLifecycleLock) {
                flyMouseGen.incrementAndGet();
                flyMouseRunIntent = false;
                ImuMouseTracker t = imuMouseTracker;
                if (t != null) {
                    t.stop();
                }
            }
            clearPendingFlyMouseDeltas();
        }

        @JavascriptInterface
        public void recalibrateFlyMouse() {
            synchronized (flyMouseLifecycleLock) {
                ImuMouseTracker t = imuMouseTracker;
                if (t != null && flyMouseRunIntent && t.isRunning()) {
                    t.recalibrate();
                }
            }
        }

        @JavascriptInterface
        public void setFlyMouseDpi(final double scale) {
            double safe = Double.isFinite(scale) ? Math.max(0.4, Math.min(6.0, scale)) : 1.2;
            synchronized (flyMouseLifecycleLock) {
                flyMouseDpi = safe;
                ImuMouseTracker t = imuMouseTracker;
                if (t != null) {
                    t.setDpiScale(safe);
                }
            }
        }

        @JavascriptInterface
        public void setFlyMousePaused(final boolean paused) {
            if (!paused) {
                final String restartError;
                final boolean didResume;
                synchronized (flyMouseLifecycleLock) {
                    ImuMouseTracker t = imuMouseTracker;
                    if (!flyMouseRunIntent) {
                        restartError = null;
                        didResume = false;
                    } else if (t == null || !t.isRunning()) {
                        restartError = startFlyMouse(flyMouseMode);
                        didResume = (restartError == null || restartError.isEmpty());
                    } else {
                        t.setPaused(false);
                        restartError = null;
                        didResume = true;
                    }
                }
                if (!didResume && (restartError == null || restartError.isEmpty())) {
                    return;
                }
                runOnUiThread(() -> {
                    final WebView wv = webView;
                    if (activityDestroyed || isFinishing() || isDestroyed() || wv == null) {
                        return;
                    }
                    if (!didResume) {
                        wv.evaluateJavascript(
                                "window.__onFlyMouseNativeState && window.__onFlyMouseNativeState(false," +
                                        JSONObject.quote(restartError) + ")", null);
                    } else {
                        wv.evaluateJavascript(
                                "window.__onFlyMouseNativeState && window.__onFlyMouseNativeState(true,'')", null);
                    }
                });
                return;
            }
            synchronized (flyMouseLifecycleLock) {
                ImuMouseTracker t = imuMouseTracker;
                if (t != null) {
                    t.setPaused(true);
                }
            }
            clearPendingFlyMouseDeltas();
        }

        @JavascriptInterface
        public void setFlyMouseInvertAxes(final boolean invert) {
            synchronized (flyMouseLifecycleLock) {
                flyMouseInvert = invert;
                ImuMouseTracker t = imuMouseTracker;
                if (t != null) {
                    t.setInvertAxes(invert);
                }
            }
        }

        @JavascriptInterface
        public void notifyFlyMouseClickImpulse() {
            synchronized (flyMouseLifecycleLock) {
                ImuMouseTracker t = imuMouseTracker;
                if (t != null) {
                    t.notifyClickImpulse();
                }
            }
            clearPendingFlyMouseDeltas();
        }

        @JavascriptInterface
        public void clearCmdSession() {
            lastCmdToken = "";
            stopFlyMouse();
            synchronized (cmdQueueLock) {
                Iterator<CmdTask> it = cmdQueue.iterator();
                while (it.hasNext()) {
                    if (!it.next().isCritical) {
                        it.remove();
                    }
                }
            }
        }

        @JavascriptInterface
        public void showSoftKeyboard() {
            runOnUiThread(() -> {
                try {
                    if (webView != null) {
                        webView.requestFocus();
                        InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
                        if (imm != null) {
                            imm.showSoftInput(webView, InputMethodManager.SHOW_IMPLICIT);
                        }
                    }
                } catch (Exception ignored) {}
            });
        }

        @JavascriptInterface
        public void hideSoftKeyboard() {
            runOnUiThread(() -> {
                try {
                    if (webView != null) {
                        InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
                        if (imm != null) {
                            imm.hideSoftInputFromWindow(webView.getWindowToken(), 0);
                        }
                    }
                } catch (Exception ignored) {}
            });
        }

        @JavascriptInterface
        public void setPinnedFingerprint(final String fp) {
            savePinnedFp(fp);
        }

        @JavascriptInterface
        public void setPinnedFingerprintForHost(final String host, final String fp) {
            savePinnedFpForHost(host, fp, true);
        }

        @JavascriptInterface
        public String getPinnedFingerprint() {
            return pinnedTlsFp;
        }

        @JavascriptInterface
        public void nativeFetchAsync(final String reqId, final String urlStr, final String method,
                                     final String headersJson, final String bodyStr, final int timeoutMs) {
            nativeFetchPool.execute(() -> {
                JSONObject res = new JSONObject();
                HttpURLConnection conn = null;
                try {
                    if (!isAllowedLanHttpUrl(urlStr)) {
                        res.put("ok", false);
                        res.put("status", 0);
                        res.put("body", "");
                        res.put("error", "blocked_non_lan_url");
                    } else {
                        URL url = new URL(urlStr);
                        conn = openDirectConnection(url);
                        conn.setInstanceFollowRedirects(false);
                        String m = (method != null && !method.trim().isEmpty()) ? method.trim().toUpperCase() : "GET";
                        conn.setRequestMethod(m);
                        int to = Math.max(800, Math.min(timeoutMs > 0 ? timeoutMs : 3000, 30000));
                        conn.setConnectTimeout(Math.min(to, 5000));
                        conn.setReadTimeout(to);
                        conn.setRequestProperty("Connection", "keep-alive");
                        if (headersJson != null && !headersJson.isEmpty()) {
                            JSONObject hdrs = new JSONObject(headersJson);
                            Iterator<String> keys = hdrs.keys();
                            while (keys.hasNext()) {
                                String k = keys.next();
                                String v = hdrs.optString(k, "");
                                if (k != null && !k.isEmpty()) {
                                    conn.setRequestProperty(k, v);
                                }
                            }
                        }
                        if (bodyStr != null && ("POST".equals(m) || "PUT".equals(m) || "PATCH".equals(m))) {
                            byte[] payload = bodyStr.getBytes(StandardCharsets.UTF_8);
                            conn.setDoOutput(true);
                            conn.setFixedLengthStreamingMode(payload.length);
                            try (OutputStream os = conn.getOutputStream()) {
                                os.write(payload);
                                os.flush();
                            }
                        }
                        int code = conn.getResponseCode();
                        InputStream is = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
                        StringBuilder sb = new StringBuilder();
                        if (is != null) {
                            try (BufferedReader br = new BufferedReader(new InputStreamReader(is, StandardCharsets.UTF_8))) {
                                char[] buf = new char[4096];
                                int n;
                                int total = 0;
                                while ((n = br.read(buf)) != -1) {
                                    total += n;
                                    if (total > 2 * 1024 * 1024) break;
                                    sb.append(buf, 0, n);
                                }
                            }
                        }
                        res.put("ok", code >= 200 && code < 300);
                        res.put("status", code);
                        res.put("body", sb.toString());
                        res.put("error", "");
                    }
                } catch (Exception e) {
                    if (conn != null) conn.disconnect();
                    try {
                        res.put("ok", false);
                        res.put("status", 0);
                        res.put("body", "");
                        res.put("error", e.getClass().getSimpleName() + ": " + (e.getMessage() != null ? e.getMessage() : ""));
                    } catch (Exception ignored) {
                    }
                }
                final String outJson = res.toString();
                runOnUiThread(() -> {
                    if (webView != null) {
                        webView.evaluateJavascript(
                                "window.__onNativeFetchDone && window.__onNativeFetchDone("
                                        + JSONObject.quote(reqId != null ? reqId : "") + ","
                                        + JSONObject.quote(outJson) + ")",
                                null
                        );
                    }
                });
            });
        }

        @JavascriptInterface
        public String listBluetoothDevices() {
            JSONObject out = new JSONObject();
            JSONArray arr = new JSONArray();
            try {
                if (!hasBluetoothConnectPerm()) {
                    if (Build.VERSION.SDK_INT >= 31) {
                        runOnUiThread(() -> requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, REQ_BT_PERM));
                    }
                    out.put("ok", false);
                    out.put("needPerm", true);
                    out.put("devices", arr);
                    return out.toString();
                }
                BluetoothAdapter adapter = getBluetoothAdapterSafe();
                if (adapter == null || !adapter.isEnabled()) {
                    out.put("ok", false);
                    out.put("error", "请先开启系统蓝牙");
                    out.put("devices", arr);
                    return out.toString();
                }
                Set<BluetoothDevice> bonded = adapter.getBondedDevices();
                if (bonded != null) {
                    for (BluetoothDevice d : bonded) {
                        JSONObject item = new JSONObject();
                        item.put("name", d.getName() != null ? d.getName() : d.getAddress());
                        item.put("address", d.getAddress());
                        int major = -1;
                        try {
                            BluetoothClass bc = d.getBluetoothClass();
                            if (bc != null) major = bc.getMajorDeviceClass();
                        } catch (Exception ignored) {}
                        boolean isComp = (major == BluetoothClass.Device.Major.COMPUTER);
                        String devType = "其他";
                        if (isComp) devType = "电脑";
                        else if (major == BluetoothClass.Device.Major.PHONE) devType = "手机";
                        else if (major == BluetoothClass.Device.Major.AUDIO_VIDEO) devType = "音频";
                        else if (major == BluetoothClass.Device.Major.PERIPHERAL) devType = "外设";
                        item.put("isComputer", isComp);
                        item.put("deviceType", devType);
                        arr.put(item);
                    }
                }
                out.put("ok", true);
                out.put("connected", btConnected);
                out.put("connectedName", btDeviceName);
                out.put("connectedAddress", btDeviceAddress);
                out.put("devices", arr);
            } catch (Exception e) {
                try {
                    out.put("ok", false);
                    out.put("error", e.getMessage() != null ? e.getMessage() : "读取蓝牙列表失败");
                    out.put("devices", arr);
                } catch (Exception ignored) {}
            }
            return out.toString();
        }

        @JavascriptInterface
        public void connectBluetoothAsync(final String address, final String token) {
            connectBluetoothSpp(address, token);
        }

        @JavascriptInterface
        public void disconnectBluetooth() {
            closeBluetoothSpp(true);
        }

        @JavascriptInterface
        public void openBluetoothSettings() {
            runOnUiThread(() -> {
                try {
                    Intent it = new Intent(Settings.ACTION_BLUETOOTH_SETTINGS);
                    it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    startActivity(it);
                } catch (Exception ignored) {}
            });
        }

        @JavascriptInterface
        public boolean isBluetoothConnected() {
            return btConnected;
        }

        @JavascriptInterface
        public void sendBluetoothJson(final String jsonLine) {
            if (!btConnected || jsonLine == null || jsonLine.isEmpty()) return;
            btSendPool.execute(() -> {
                synchronized (btLock) {
                    if (!btConnected || btOut == null) return;
                    try {
                        byte[] raw = (jsonLine.endsWith("\n") ? jsonLine : (jsonLine + "\n")).getBytes(StandardCharsets.UTF_8);
                        btOut.write(raw);
                        btOut.flush();
                    } catch (Exception e) {
                        closeBluetoothSpp(true);
                    }
                }
            });
        }

        @JavascriptInterface
        public void nativeFetchBinaryAsync(final String reqId, final String urlStr, final String method,
                                           final String headersJson, final String base64Body, final int timeoutMs) {
            nativeFetchPool.execute(() -> {
                JSONObject res = new JSONObject();
                HttpURLConnection conn = null;
                try {
                    if (!isAllowedLanHttpUrl(urlStr)) {
                        res.put("ok", false);
                        res.put("status", 0);
                        res.put("base64", "");
                        res.put("error", "blocked_non_lan_url");
                    } else {
                        URL url = new URL(urlStr);
                        conn = openDirectConnection(url);
                        conn.setInstanceFollowRedirects(false);
                        String m = (method != null && !method.trim().isEmpty()) ? method.trim().toUpperCase() : "GET";
                        conn.setRequestMethod(m);
                        int to = Math.max(1500, Math.min(timeoutMs > 0 ? timeoutMs : 12000, 30000));
                        conn.setConnectTimeout(Math.min(to, 5000));
                        conn.setReadTimeout(to);
                        if (headersJson != null && !headersJson.isEmpty()) {
                            JSONObject hdrs = new JSONObject(headersJson);
                            Iterator<String> keys = hdrs.keys();
                            while (keys.hasNext()) {
                                String k = keys.next();
                                String v = hdrs.optString(k, "");
                                if (k != null && !k.isEmpty()) conn.setRequestProperty(k, v);
                            }
                        }
                        if (base64Body != null && !base64Body.isEmpty() && ("POST".equals(m) || "PUT".equals(m))) {
                            byte[] payload = Base64.decode(base64Body, Base64.DEFAULT);
                            conn.setDoOutput(true);
                            conn.setFixedLengthStreamingMode(payload.length);
                            try (OutputStream os = conn.getOutputStream()) {
                                os.write(payload);
                                os.flush();
                            }
                        }
                        int code = conn.getResponseCode();
                        String b64Out = "";
                        boolean tooLarge = false;
                        if (code == 200) {
                            try (InputStream is = conn.getInputStream();
                                 ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
                                byte[] buf = new byte[32768];
                                int n;
                                int total = 0;
                                while ((n = is.read(buf)) > 0) {
                                    total += n;
                                    if (total > 12 * 1024 * 1024) {
                                        tooLarge = true;
                                        break;
                                    }
                                    baos.write(buf, 0, n);
                                }
                                if (!tooLarge) {
                                    b64Out = Base64.encodeToString(baos.toByteArray(), Base64.NO_WRAP);
                                }
                            }
                        } else {
                            InputStream errStream = conn.getErrorStream();
                            if (errStream != null) {
                                try {
                                    byte[] drain = new byte[1024];
                                    while (errStream.read(drain) > 0) {}
                                } catch (Exception ignored) {
                                } finally {
                                    try { errStream.close(); } catch (Exception ignored) {}
                                }
                            }
                        }
                        if (tooLarge) {
                            res.put("ok", false);
                            res.put("status", 413);
                            res.put("base64", "");
                            res.put("error", "response_too_large");
                        } else {
                            res.put("ok", code >= 200 && code < 300);
                            res.put("status", code);
                            res.put("base64", b64Out);
                            res.put("error", "");
                        }
                    }
                } catch (Exception e) {
                    try {
                        res.put("ok", false);
                        res.put("status", 0);
                        res.put("base64", "");
                        res.put("error", e.getClass().getSimpleName() + ": " + (e.getMessage() != null ? e.getMessage() : ""));
                    } catch (Exception ignored) {}
                } finally {
                    if (conn != null) conn.disconnect();
                }
                final String outJson = res.toString();
                runOnUiThread(() -> {
                    if (webView != null) {
                        webView.evaluateJavascript(
                                "window.__onNativeBinaryDone && window.__onNativeBinaryDone("
                                        + JSONObject.quote(reqId != null ? reqId : "") + ","
                                        + JSONObject.quote(outJson) + ")",
                                null
                        );
                    }
                });
            });
        }

        @JavascriptInterface
        public void setOrientation(final String mode) {
            runOnUiThread(() -> {
                if ("landscape".equals(mode)) {
                    setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE);
                } else if ("portrait".equals(mode)) {
                    setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT);
                } else {
                    setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED);
                }
            });
        }

        @JavascriptInterface
        public String getScreenInfo() {
            try {
                DisplayMetrics dm = getResources().getDisplayMetrics();
                float density = dm.density > 0 ? dm.density : 1f;
                int wDp = Math.round(dm.widthPixels / density);
                int hDp = Math.round(dm.heightPixels / density);
                int minDp = Math.min(wDp, hDp);
                JSONObject o = new JSONObject();
                o.put("widthDp", wDp);
                o.put("heightDp", hDp);
                o.put("isPortrait", hDp > wDp);
                o.put("isCompact", minDp < 520 || wDp < 680);
                return o.toString();
            } catch (Exception ignored) {
                return "{}";
            }
        }

        @JavascriptInterface
        public void vibrate(int ms) {
            final long dur = Math.max(8, Math.min(60, ms));
            if (vibrator == null || !vibrator.hasVibrator()) {
                runOnUiThread(() -> {
                    try {
                        if (webView != null) {
                            webView.performHapticFeedback(
                                    HapticFeedbackConstants.KEYBOARD_TAP,
                                    HapticFeedbackConstants.FLAG_IGNORE_GLOBAL_SETTING);
                        }
                    } catch (Exception ignored) {}
                });
                return;
            }
            try {
                VibrationEffect eff;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && dur <= 10) {
                    eff = VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK);
                } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && dur <= 18) {
                    eff = VibrationEffect.createPredefined(VibrationEffect.EFFECT_CLICK);
                } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    int amp = (dur <= 10) ? 105 : (dur <= 18 ? 160 : 210);
                    eff = VibrationEffect.createOneShot(Math.max(12, dur), amp);
                } else {
                    vibrator.vibrate(Math.max(12, dur));
                    return;
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    VibrationAttributes attrs = new VibrationAttributes.Builder()
                            .setUsage(VibrationAttributes.USAGE_TOUCH)
                            .build();
                    vibrator.vibrate(eff, attrs);
                } else {
                    vibrator.vibrate(eff);
                }
            } catch (Exception ignored) {
            }
        }

        @JavascriptInterface
        public String getClipboardText() {
            try {
                ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                if (cm == null || !cm.hasPrimaryClip()) return "";
                ClipData clip = cm.getPrimaryClip();
                if (clip == null || clip.getItemCount() == 0) return "";
                CharSequence cs = clip.getItemAt(0).coerceToText(MainActivity.this);
                return cs != null ? cs.toString() : "";
            } catch (Exception ignored) {
                return "";
            }
        }

        @JavascriptInterface
        public boolean setClipboardText(final String text) {
            try {
                ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                if (cm == null) return false;
                cm.setPrimaryClip(ClipData.newPlainText("My Computer", text != null ? text : ""));
                return true;
            } catch (Exception ignored) {
                return false;
            }
        }

        @JavascriptInterface
        public void setTheme(final boolean dark) {
            runOnUiThread(() -> {
                int bg = Color.parseColor(dark ? "#101216" : "#FCFCFD");
                Window win = getWindow();
                if (win != null) {
                    win.getDecorView().setBackgroundColor(bg);
                    win.setStatusBarColor(bg);
                    win.setNavigationBarColor(bg);
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                        WindowInsetsController ctrl = win.getInsetsController();
                        if (ctrl != null) {
                            int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                                    | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                            ctrl.setSystemBarsAppearance(dark ? 0 : mask, mask);
                        }
                    }
                }
                if (rootLayout != null) rootLayout.setBackgroundColor(bg);
                if (webView != null) webView.setBackgroundColor(bg);
                applyImmersiveMode();
            });
        }

        @JavascriptInterface
        public boolean isPhoneCursorServiceEnabled() {
            return TabletCursorService.isRunning();
        }

        @JavascriptInterface
        public void openAccessibilitySettings() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    try {
                        Intent intent = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS);
                        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                        startActivity(intent);
                    } catch (Exception ignored) {
                        Toast.makeText(MainActivity.this, "请在系统设置中开启「无障碍 → My Computer 触控光标」", Toast.LENGTH_LONG).show();
                    }
                }
            });
        }

        @JavascriptInterface
        public String getPhoneTouchpadStatus() {
            return getPhonePointerReceiver().getStatusJson();
        }

        @JavascriptInterface
        public void pairPhoneTouchpad(final String host, final String code) {
            getPhonePointerReceiver().pairAndConnect(host, code);
        }

        @JavascriptInterface
        public void connectPhoneTouchpad(final String host) {
            getPhonePointerReceiver().connectSaved(host);
        }

        @JavascriptInterface
        public void disconnectPhoneTouchpad() {
            getPhonePointerReceiver().disconnect();
        }

        @JavascriptInterface
        public String setPhoneTouchpadPrefs(final boolean naturalScroll, final double cursorSpeed) {
            return getPhonePointerReceiver().updateInputPrefs(naturalScroll, (float) cursorSpeed);
        }

        @JavascriptInterface
        public void pullPhoneClipboardAsync(final String cbId) {
            nativeFetchPool.execute(new Runnable() {
                @Override
                public void run() {
                    final String json = getPhonePointerReceiver().pullPhoneClipboard();
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            try {
                                JSONObject obj = new JSONObject(json);
                                if (obj.optBoolean("ok", false)) {
                                    String txt = obj.optString("text", "");
                                    if (!txt.isEmpty()) {
                                        ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                                        if (cm != null) {
                                            cm.setPrimaryClip(ClipData.newPlainText("My Computer", txt));
                                        }
                                    }
                                }
                            } catch (Exception ignored) {
                            }
                            if (webView != null) {
                                String js = "window.__onPhoneClipResult && window.__onPhoneClipResult("
                                        + JSONObject.quote(cbId != null ? cbId : "") + ","
                                        + JSONObject.quote(json) + ");";
                                        webView.evaluateJavascript(js, null);
                                    }
                                }
                            });
                        }
                    });
                }

                @JavascriptInterface
                public void listPhoneFilesAsync(final String cbId) {
                    nativeFetchPool.execute(new Runnable() {
                        @Override
                        public void run() {
                            final String json = getPhonePointerReceiver().listPhoneFiles();
                            runOnUiThread(new Runnable() {
                                @Override
                                public void run() {
                                    if (webView != null) {
                                        String js = "window.__onPhoneFilesResult && window.__onPhoneFilesResult("
                                                + JSONObject.quote(cbId != null ? cbId : "") + ","
                                                + JSONObject.quote(json) + ");";
                                        webView.evaluateJavascript(js, null);
                                    }
                                }
                            });
                        }
                    });
                }

                @JavascriptInterface
                public void ringPhoneAsync(final String action, final boolean silent, final String cbId) {
                    nativeFetchPool.execute(new Runnable() {
                        @Override
                        public void run() {
                            final String json = getPhonePointerReceiver().ringPhone(action, silent);
                            runOnUiThread(new Runnable() {
                                @Override
                                public void run() {
                                    if (webView != null) {
                                        String js = "window.__onPhoneClipResult && window.__onPhoneClipResult("
                                                + JSONObject.quote(cbId != null ? cbId : "") + ","
                                                + JSONObject.quote(json) + ");";
                                        webView.evaluateJavascript(js, null);
                                    }
                                }
                            });
                        }
                    });
                }

                @JavascriptInterface
                public void sendHarmonyCmdAsync(final String cmdJson, final String cbId) {
                    hmCmdPool.execute(new Runnable() {
                        @Override
                        public void run() {
                            final String json = getPhonePointerReceiver().sendHarmonyCmd(cmdJson);
                            if (cbId != null && !cbId.isEmpty()) {
                                runOnUiThread(new Runnable() {
                                    @Override
                                    public void run() {
                                        if (webView != null) {
                                            String js = "window.__onPhoneClipResult && window.__onPhoneClipResult("
                                                    + JSONObject.quote(cbId) + ","
                                                    + JSONObject.quote(json) + ");";
                                            webView.evaluateJavascript(js, null);
                                        }
                                    }
                                });
                            }
                        }
                    });
                }

                @JavascriptInterface
                public void downloadPhoneFileNative(final String filename) {
                    final String host = getPhonePointerReceiver().getPairedPhoneHost();
                    final String tok = getPhonePointerReceiver().getPairedPhoneToken();
                    if (host.isEmpty() || tok.isEmpty()) {
                        runOnUiThread(() -> Toast.makeText(MainActivity.this, "请先配对鸿蒙设备", Toast.LENGTH_SHORT).show());
                        return;
                    }
                    if (filename == null || filename.trim().isEmpty()) {
                        return;
                    }
                    startPhoneDirectDownload(host, tok, filename.trim());
                }

                @JavascriptInterface
                public void uploadPhoneFilesNative(final boolean imagesOnly) {
                    final String host = getPhonePointerReceiver().getPairedPhoneHost();
                    final String tok = getPhonePointerReceiver().getPairedPhoneToken();
                    if (host.isEmpty() || tok.isEmpty()) {
                        runOnUiThread(() -> Toast.makeText(MainActivity.this, "请先配对鸿蒙设备", Toast.LENGTH_SHORT).show());
                        return;
                    }
                    runOnUiThread(() -> {
                        try {
                            Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                            intent.addCategory(Intent.CATEGORY_OPENABLE);
                            intent.setType(imagesOnly ? "image/*" : "*/*");
                            intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                            startActivityForResult(
                                    Intent.createChooser(intent, imagesOnly ? "选择图片直传鸿蒙设备" : "选择文件直传鸿蒙设备"),
                                    PHONE_UPLOAD_REQ);
                        } catch (Exception e) {
                            Toast.makeText(MainActivity.this, "无法打开文件选择器", Toast.LENGTH_SHORT).show();
                        }
                    });
                }

                @JavascriptInterface
                public void pushPhoneClipboardAsync(final String rawText, final String cbId) {
            String initial = rawText != null ? rawText : "";
            if (initial.isEmpty()) {
                try {
                    ClipboardManager cm = (ClipboardManager) getSystemService(CLIPBOARD_SERVICE);
                    if (cm != null && cm.hasPrimaryClip() && cm.getPrimaryClip() != null
                            && cm.getPrimaryClip().getItemCount() > 0) {
                        CharSequence cs = cm.getPrimaryClip().getItemAt(0).coerceToText(MainActivity.this);
                        if (cs != null) initial = cs.toString();
                    }
                } catch (Exception ignored) {
                }
            }
            final String payload = initial;
            nativeFetchPool.execute(new Runnable() {
                @Override
                public void run() {
                    final String json = payload.isEmpty()
                            ? "{\"ok\":false,\"error\":\"平板剪贴板为空\"}"
                            : getPhonePointerReceiver().pushPhoneClipboard(payload);
                    runOnUiThread(new Runnable() {
                        @Override
                        public void run() {
                            if (webView != null) {
                                String js = "window.__onPhoneClipResult && window.__onPhoneClipResult("
                                        + JSONObject.quote(cbId != null ? cbId : "") + ","
                                        + JSONObject.quote(json) + ");";
                                webView.evaluateJavascript(js, null);
                            }
                        }
                    });
                }
            });
        }
    }

    private void startPhoneDirectUploadBatch(final List<Uri> batch) {
        final String host = getPhonePointerReceiver().getPairedPhoneHost();
        final String tok = getPhonePointerReceiver().getPairedPhoneToken();
        if (host.isEmpty() || tok.isEmpty()) {
            Toast.makeText(this, "尚未配对鸿蒙设备", Toast.LENGTH_SHORT).show();
            return;
        }
        Toast.makeText(this, "正在直传 " + batch.size() + " 个文件到鸿蒙设备...", Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            int okCount = 0;
            String lastName = "";
            for (Uri uri : batch) {
                String fname = resolveDisplayName(uri);
                lastName = fname;
                if (uploadUriToHarmonyPeer(host, tok, uri, fname)) {
                    okCount++;
                }
            }
            final int fOk = okCount;
            final int fTotal = batch.size();
            final String fLast = lastName;
            runOnUiThread(() -> {
                String msg = fOk == fTotal
                        ? (fTotal == 1 ? "已直传到鸿蒙设备：" + fLast : "已直传 " + fOk + " 个文件到鸿蒙设备")
                        : "直传完成：成功 " + fOk + "/" + fTotal + " 个";
                Toast.makeText(MainActivity.this, msg, Toast.LENGTH_LONG).show();
                if (webView != null) {
                    webView.evaluateJavascript(
                            "window.__onPhoneFilesUpdated && window.__onPhoneFilesUpdated("
                                    + JSONObject.quote(msg) + "," + (fOk > 0) + ");", null);
                }
            });
        }, "PhoneDirectUploader").start();
    }

    private boolean uploadUriToHarmonyPeer(String host, String tok, Uri uri, String filename) {
        HttpURLConnection conn = null;
        try {
            String encName = URLEncoder.encode(filename, "UTF-8").replace("+", "%20");
            URL url = new URL("http://" + host + ":19810/api/files/upload");
            conn = openDirectConnection(url);
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(8000);
            conn.setDoOutput(true);
            conn.setRequestProperty("X-MyComputer-Token", tok);
            conn.setRequestProperty("X-Filename", encName);
            conn.setRequestProperty("Content-Type", "application/octet-stream");

            long knownLen = resolveDisplaySize(uri);
            if (knownLen > 0) {
                conn.setReadTimeout(computeTransferReadTimeoutMs(knownLen));
                conn.setFixedLengthStreamingMode(knownLen);
                try (InputStream in = getContentResolver().openInputStream(uri);
                     OutputStream out = conn.getOutputStream()) {
                    if (in == null) return false;
                    byte[] buf = new byte[262144];
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                    }
                    out.flush();
                }
            } else {
                File tmp = File.createTempFile("mc_hpeer_", ".tmp", getCacheDir());
                try {
                    long totalLen = 0;
                    try (InputStream in = getContentResolver().openInputStream(uri);
                         OutputStream fos = new FileOutputStream(tmp)) {
                        if (in == null) return false;
                        byte[] buf = new byte[262144];
                        int n;
                        while ((n = in.read(buf)) > 0) {
                            fos.write(buf, 0, n);
                            totalLen += n;
                        }
                    }
                    conn.setReadTimeout(computeTransferReadTimeoutMs(totalLen));
                    conn.setFixedLengthStreamingMode(totalLen);
                    try (InputStream fis = new java.io.FileInputStream(tmp);
                         OutputStream out = conn.getOutputStream()) {
                        byte[] buf = new byte[262144];
                        int n;
                        while ((n = fis.read(buf)) > 0) {
                            out.write(buf, 0, n);
                        }
                        out.flush();
                    }
                } finally {
                    if (tmp.exists()) tmp.delete();
                }
            }
            int code = conn.getResponseCode();
            return code >= 200 && code < 300;
        } catch (Exception ignored) {
            return false;
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private void startPhoneDirectDownload(final String host, final String tok, final String filename) {
        final String safeName = filename.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_").trim();
        if (safeName.isEmpty()) return;
        runOnUiThread(() -> Toast.makeText(MainActivity.this, "正在从鸿蒙设备下载：" + safeName, Toast.LENGTH_SHORT).show());
        new Thread(() -> {
            HttpURLConnection conn = null;
            Uri insertedUri = null;
            File outFile = null;
            try {
                String encName = URLEncoder.encode(filename, "UTF-8").replace("+", "%20");
                URL url = new URL("http://" + host + ":19810/api/files/download?name=" + encName);
                conn = openDirectConnection(url);
                conn.setInstanceFollowRedirects(false);
                conn.setRequestMethod("GET");
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(120000);
                conn.setRequestProperty("X-MyComputer-Token", tok);
                int code = conn.getResponseCode();
                if (code != 200) {
                    runOnUiThread(() -> Toast.makeText(MainActivity.this, "下载失败 (HTTP " + code + ")", Toast.LENGTH_SHORT).show());
                    return;
                }
                long expected = conn.getContentLengthLong();
                long got = 0;
                try (InputStream is = conn.getInputStream()) {
                    OutputStream os;
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        ContentValues cv = new ContentValues();
                        cv.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
                        cv.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/MyComputer");
                        cv.put(MediaStore.Downloads.IS_PENDING, 1);
                        ContentResolver cr = getContentResolver();
                        insertedUri = cr.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, cv);
                        if (insertedUri == null) throw new Exception("MediaStore insert failed");
                        os = cr.openOutputStream(insertedUri);
                    } else {
                        File dir;
                        boolean canWritePublic = (checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE)
                                == android.content.pm.PackageManager.PERMISSION_GRANTED);
                        if (canWritePublic) {
                            dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "MyComputer");
                        } else {
                            File appDl = getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
                            dir = new File(appDl != null ? appDl : getFilesDir(), "MyComputer");
                        }
                        if (!dir.exists()) dir.mkdirs();
                        outFile = new File(dir, safeName);
                        String canonDir = dir.getCanonicalPath();
                        String canonOut = outFile.getCanonicalPath();
                        if (!canonOut.startsWith(canonDir + File.separator)) {
                            throw new SecurityException("invalid download path");
                        }
                        os = new FileOutputStream(outFile);
                    }
                    if (os == null) throw new Exception("OutputStream unavailable");
                    try (OutputStream out = os) {
                        byte[] buf = new byte[262144];
                        int n;
                        while ((n = is.read(buf)) > 0) {
                            out.write(buf, 0, n);
                            got += n;
                        }
                        out.flush();
                    }
                }
                if (expected > 0 && got != expected) {
                    throw new Exception("incomplete download (" + got + "/" + expected + ")");
                }
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && insertedUri != null) {
                    ContentValues done = new ContentValues();
                    done.put(MediaStore.Downloads.IS_PENDING, 0);
                    getContentResolver().update(insertedUri, done, null, null);
                }
                runOnUiThread(() -> Toast.makeText(MainActivity.this, "已保存到 Downloads/MyComputer/" + safeName, Toast.LENGTH_LONG).show());
            } catch (Exception e) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && insertedUri != null) {
                    try {
                        getContentResolver().delete(insertedUri, null, null);
                    } catch (Exception ignored) {
                    }
                } else if (outFile != null && outFile.exists()) {
                    outFile.delete();
                }
                runOnUiThread(() -> Toast.makeText(MainActivity.this, "下载失败: " + e.getMessage(), Toast.LENGTH_SHORT).show());
            } finally {
                if (conn != null) conn.disconnect();
            }
        }, "PhoneDirectDownloader").start();
    }
}
