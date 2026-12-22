package com.pivotlink.tablet;

import android.app.Activity;
import android.content.ClipData;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.VibrationAttributes;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.view.HapticFeedbackConstants;
import android.view.View;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {
    private static final String ASSET_URL = "file:///android_asset/tablet.html";
    private static final int FILE_CHOOSER_REQ = 1001;

    private FrameLayout rootLayout;
    private WebView webView;
    private ValueCallback<Uri[]> fileCallback;
    private Vibrator vibrator;
    // Dedicated single-threaded FIFO HTTP/1.1 executor: bypasses WebView CORS/PNA/keepalive limits
    // and guarantees strict delivery order for mouse_btn down/up and keyboard events.
    private final ExecutorService cmdExecutor = Executors.newSingleThreadExecutor();
    private volatile String lastCmdUrl = "";
    private volatile String lastCmdToken = "";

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
    }

    private void setupWebView(WebView wv) {
        WebSettings s = wv.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setAllowFileAccessFromFileURLs(true);
        s.setAllowUniversalAccessFromFileURLs(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);

        wv.addJavascriptInterface(new NativeBridge(), "AndroidBridge");
        wv.setWebViewClient(new WebViewClient());
        wv.setWebChromeClient(new TabletWebChromeClient());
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
    protected void onPause() {
        super.onPause();
        if (webView != null) {
            webView.evaluateJavascript("window.__onNativePause && window.__onNativePause()", null);
        }
        // Safety fallback: release any held mouse buttons/keys on PC when app backgrounds
        if (lastCmdUrl != null && !lastCmdUrl.isEmpty() && lastCmdToken != null && !lastCmdToken.isEmpty()) {
            dispatchNativeCmd(lastCmdUrl, lastCmdToken, "{\"type\":\"release_all\"}");
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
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
        cmdExecutor.shutdownNow();
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    private void notifyCmdResult(final int statusCode, final boolean uipiBlocked, final String errMsg) {
        if (webView == null) return;
        final String safeErr = errMsg == null ? "" : errMsg.replace("\\", "\\\\").replace("'", "\\'");
        runOnUiThread(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "window.__onNativeCmdResult && window.__onNativeCmdResult("
                                + statusCode + "," + (uipiBlocked ? "true" : "false") + ",'" + safeErr + "')",
                        null);
            }
        });
    }

    private void dispatchNativeCmd(final String targetUrl, final String token, final String jsonBody) {
        if (targetUrl == null || targetUrl.isEmpty() || token == null || token.isEmpty() || jsonBody == null) {
            return;
        }
        lastCmdUrl = targetUrl;
        lastCmdToken = token;
        cmdExecutor.execute(() -> {
            HttpURLConnection conn = null;
            try {
                URL url = new URL(targetUrl);
                conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(1500);
                conn.setReadTimeout(2000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                conn.setRequestProperty("X-Tablet-Token", token);
                conn.setRequestProperty("Connection", "keep-alive");

                byte[] payload = jsonBody.getBytes(StandardCharsets.UTF_8);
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
                String body = sb.toString();
                boolean uipiBlocked = body.contains("\"uipiBlocked\":true") || body.contains("\"uipiBlocked\": true");
                if (code == 401 || code == 403 || uipiBlocked) {
                    notifyCmdResult(code, uipiBlocked, "");
                } else if (code >= 200 && code < 300) {
                    notifyCmdResult(200, false, "");
                } else {
                    notifyCmdResult(code, false, "HTTP " + code);
                }
            } catch (Exception e) {
                notifyCmdResult(0, false, e.getClass().getSimpleName());
            } finally {
                if (conn != null) {
                    conn.disconnect();
                }
            }
        });
    }

    private class NativeBridge {
        @JavascriptInterface
        public void sendCmd(final String targetUrl, final String token, final String jsonBody) {
            dispatchNativeCmd(targetUrl, token, jsonBody);
        }

        @JavascriptInterface
        public void vibrate(int ms) {
            final long dur = Math.max(18, Math.min(90, ms));
            runOnUiThread(() -> {
                try {
                    if (webView != null) {
                        webView.performHapticFeedback(
                                HapticFeedbackConstants.KEYBOARD_TAP,
                                HapticFeedbackConstants.FLAG_IGNORE_GLOBAL_SETTING);
                    }
                } catch (Exception ignored) {
                }
            });
            if (vibrator == null || !vibrator.hasVibrator()) return;
            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    VibrationEffect eff = VibrationEffect.createOneShot(dur, 255);
                    VibrationAttributes attrs = new VibrationAttributes.Builder()
                            .setUsage(VibrationAttributes.USAGE_TOUCH)
                            .build();
                    vibrator.vibrate(eff, attrs);
                } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    vibrator.vibrate(VibrationEffect.createOneShot(dur, 255));
                } else {
                    vibrator.vibrate(dur);
                }
            } catch (Exception ignored) {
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
    }
}
