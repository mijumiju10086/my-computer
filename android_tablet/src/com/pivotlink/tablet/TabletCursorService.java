package com.pivotlink.tablet;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.content.res.Configuration;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

/**
 * AccessibilityService providing a floating mouse pointer overlay and real touch/gesture injection
 * so a HarmonyOS phone trackpad can directly control this Android tablet without a PC or root.
 * Strictly silent (zero audio APIs).
 */
public class TabletCursorService extends AccessibilityService {
    private static volatile TabletCursorService sInstance;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private WindowManager windowManager;
    private PointerOverlayView pointerView;
    private WindowManager.LayoutParams pointerParams;

    private int screenW = 1920;
    private int screenH = 1200;
    private float cursorX = 960f;
    private float cursorY = 600f;
    private boolean pointerVisible = false;
    private volatile boolean naturalScroll = true;
    private volatile float cursorSpeed = 1.35f;

    private boolean leftDown = false;
    private float downX = 0f;
    private float downY = 0f;
    private long downTs = 0L;

    private static final long SCROLL_SWIPE_MS = 110L;
    private static final long SCROLL_THROTTLE_MS = 130L;

    private int scrollAccY = 0;
    private int scrollAccX = 0;
    private long lastScrollDispatchMs = 0L;
    private boolean scrollFlushScheduled = false;

    private boolean gestureInFlight = false;
    private GestureDescription pendingGesture = null;

    private final Runnable flushScrollTask = new Runnable() {
        @Override
        public void run() {
            scrollFlushScheduled = false;
            flushAccumulatedScroll();
        }
    };

    private final Runnable hidePointerTask = new Runnable() {
        @Override
        public void run() {
            if (pointerView != null && pointerVisible) {
                pointerView.setVisibility(View.INVISIBLE);
                pointerVisible = false;
            }
        }
    };

    public static boolean isRunning() {
        return sInstance != null;
    }

    public static TabletCursorService getInstance() {
        return sInstance;
    }

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        sInstance = this;
        try {
            android.content.SharedPreferences sp = getSharedPreferences("mc_phone_touchpad", MODE_PRIVATE);
            naturalScroll = sp.getBoolean("natural_scroll", true);
            cursorSpeed = clamp(sp.getFloat("cursor_speed", 1.35f), 0.6f, 2.5f);
        } catch (Exception ignored) {
        }
        windowManager = (WindowManager) getSystemService(WINDOW_SERVICE);
        refreshScreenSize();
        cursorX = screenW * 0.5f;
        cursorY = screenH * 0.5f;
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                attachOverlay();
            }
        });
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        // Pure gesture/cursor service; no accessibility event inspection required.
    }

    @Override
    public void onInterrupt() {
        // Nothing to interrupt.
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        refreshScreenSize();
        cursorX = clamp(cursorX, 2f, Math.max(2f, screenW - 3f));
        cursorY = clamp(cursorY, 2f, Math.max(2f, screenH - 3f));
        downX = clamp(downX, 2f, Math.max(2f, screenW - 3f));
        downY = clamp(downY, 2f, Math.max(2f, screenH - 3f));
        if (pointerVisible) {
            updateOverlayPosition();
        }
    }

    @Override
    public void onDestroy() {
        if (sInstance == this) {
            sInstance = null;
        }
        mainHandler.removeCallbacksAndMessages(null);
        detachOverlay();
        super.onDestroy();
    }

    private void refreshScreenSize() {
        try {
            if (windowManager != null) {
                DisplayMetrics dm = new DisplayMetrics();
                windowManager.getDefaultDisplay().getRealMetrics(dm);
                if (dm.widthPixels > 100 && dm.heightPixels > 100) {
                    screenW = dm.widthPixels;
                    screenH = dm.heightPixels;
                }
            }
        } catch (Exception ignored) {
        }
    }

    private void attachOverlay() {
        if (windowManager == null || pointerView != null) {
            return;
        }
        try {
            pointerView = new PointerOverlayView(this);
            int overlayType = Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP_MR1
                    ? WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY
                    : WindowManager.LayoutParams.TYPE_PHONE;
            int flags = WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                    | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                    | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
                    | WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS;
            pointerParams = new WindowManager.LayoutParams(
                    64, 64, overlayType, flags, PixelFormat.TRANSLUCENT);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                pointerParams.layoutInDisplayCutoutMode =
                        WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES;
            }
            pointerParams.gravity = Gravity.TOP | Gravity.START;
            pointerParams.x = Math.round(cursorX);
            pointerParams.y = Math.round(cursorY);
            pointerView.setVisibility(View.INVISIBLE);
            pointerVisible = false;
            windowManager.addView(pointerView, pointerParams);
        } catch (Exception ignored) {
            pointerView = null;
            pointerParams = null;
        }
    }

    private void detachOverlay() {
        if (windowManager != null && pointerView != null) {
            try {
                windowManager.removeViewImmediate(pointerView);
            } catch (Exception ignored) {
            }
        }
        pointerView = null;
        pointerParams = null;
        pointerVisible = false;
    }

    private void scheduleAutoHide() {
        mainHandler.removeCallbacks(hidePointerTask);
        mainHandler.postDelayed(hidePointerTask, 8000L);
    }

    private void updateOverlayPosition() {
        if (windowManager == null || pointerView == null || pointerParams == null) {
            attachOverlay();
        }
        if (windowManager == null || pointerView == null || pointerParams == null) {
            return;
        }
        if (!pointerVisible) {
            pointerView.setVisibility(View.VISIBLE);
            pointerVisible = true;
        }
        pointerParams.x = Math.round(cursorX) - 4;
        pointerParams.y = Math.round(cursorY) - 4;
        try {
            windowManager.updateViewLayout(pointerView, pointerParams);
        } catch (Exception ignored) {
        }
        scheduleAutoHide();
    }

    public void updateInputPrefs(boolean natural, float speed) {
        this.naturalScroll = natural;
        this.cursorSpeed = clamp(speed, 0.6f, 2.5f);
    }

    private final Object moveCoalesceLock = new Object();
    private int pendingMoveDx = 0;
    private int pendingMoveDy = 0;
    private boolean moveFlushScheduled = false;
    private final Runnable moveFlushRunnable = new Runnable() {
        @Override
        public void run() {
            int dx;
            int dy;
            synchronized (moveCoalesceLock) {
                dx = pendingMoveDx;
                dy = pendingMoveDy;
                pendingMoveDx = 0;
                pendingMoveDy = 0;
                moveFlushScheduled = false;
            }
            if (dx == 0 && dy == 0) {
                return;
            }
            // User-configurable pointer speed scaling for tablet screens
            float sp = cursorSpeed;
            cursorX = clamp(cursorX + dx * sp, 2f, Math.max(2f, screenW - 3f));
            cursorY = clamp(cursorY + dy * sp, 2f, Math.max(2f, screenH - 3f));
            updateOverlayPosition();
        }
    };

    public void handleMove(final int dx, final int dy) {
        if (dx == 0 && dy == 0) {
            return;
        }
        boolean scheduleNow = false;
        synchronized (moveCoalesceLock) {
            pendingMoveDx += dx;
            pendingMoveDy += dy;
            if (!moveFlushScheduled) {
                moveFlushScheduled = true;
                scheduleNow = true;
            }
        }
        if (scheduleNow) {
            mainHandler.postDelayed(moveFlushRunnable, 12L);
        }
    }

    public void handleClick(final String button) {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                updateOverlayPosition();
                if ("right".equals(button)) {
                    performGlobalAction(GLOBAL_ACTION_BACK);
                } else {
                    dispatchTap(cursorX, cursorY, 35L);
                }
            }
        });
    }

    public void handleMouseBtn(final String button, final String state) {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                updateOverlayPosition();
                if ("right".equals(button)) {
                    if ("down".equals(state)) {
                        performGlobalAction(GLOBAL_ACTION_BACK);
                    }
                    return;
                }
                if (!"left".equals(button)) {
                    return;
                }
                if ("down".equals(state)) {
                    leftDown = true;
                    downX = cursorX;
                    downY = cursorY;
                    downTs = System.currentTimeMillis();
                    if (pointerView != null) {
                        pointerView.setPressedVisual(true);
                    }
                } else if ("up".equals(state)) {
                    boolean wasDown = leftDown;
                    leftDown = false;
                    if (pointerView != null) {
                        pointerView.setPressedVisual(false);
                    }
                    if (!wasDown) {
                        return;
                    }
                    float dist = (float) Math.hypot(cursorX - downX, cursorY - downY);
                    long dur = System.currentTimeMillis() - downTs;
                    if (dist < 18f) {
                        long tapDur = dur > 420L ? Math.min(dur, 700L) : 35L;
                        dispatchTap(cursorX, cursorY, tapDur);
                    } else {
                        long swipeDur = Math.max(120L, Math.min(480L, dur));
                        dispatchSwipe(downX, downY, cursorX, cursorY, swipeDur);
                    }
                }
            }
        });
    }

    public void handleScroll(final int delta, final boolean horizontal) {
        if (delta == 0) {
            return;
        }
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                refreshScreenSize();
                updateOverlayPosition();
                if (horizontal) {
                    scrollAccX += delta;
                } else {
                    scrollAccY += delta;
                }
                long now = System.currentTimeMillis();
                long elapsed = now - lastScrollDispatchMs;
                if (elapsed < SCROLL_THROTTLE_MS || gestureInFlight) {
                    if (!scrollFlushScheduled) {
                        scrollFlushScheduled = true;
                        long delay = Math.max(30L, SCROLL_THROTTLE_MS - Math.max(0L, elapsed));
                        mainHandler.postDelayed(flushScrollTask, delay);
                    }
                    return;
                }
                flushAccumulatedScroll();
            }
        });
    }

    private void flushAccumulatedScroll() {
        if (scrollAccY == 0 && scrollAccX == 0) {
            return;
        }
        if (gestureInFlight) {
            if (!scrollFlushScheduled) {
                scrollFlushScheduled = true;
                mainHandler.postDelayed(flushScrollTask, 45L);
            }
            return;
        }
        refreshScreenSize();
        lastScrollDispatchMs = System.currentTimeMillis();
        float scrollDir = naturalScroll ? 1f : -1f;
        if (scrollAccY != 0) {
            int acc = scrollAccY;
            scrollAccY = 0;
            // Win32 WHEEL convention: positive delta = scroll up (finger swipes down, +Y).
            float dy = clamp(acc * 2.4f * scrollDir, -420f, 420f);
            if (Math.abs(dy) < 55f) {
                dy = dy > 0 ? 55f : -55f;
            }
            float cx = clamp(cursorX, 24f, Math.max(24f, screenW - 24f));
            float y1 = clamp(cursorY, 80f, Math.max(80f, screenH - 80f));
            // Shift start point if cursor is too close to the screen edge so the swipe is not clipped.
            if (y1 + dy < 24f) {
                y1 = clamp(24f - dy, 24f, Math.max(24f, screenH - 24f));
            } else if (y1 + dy > screenH - 24f) {
                y1 = clamp(screenH - 24f - dy, 24f, Math.max(24f, screenH - 24f));
            }
            float y2 = clamp(y1 + dy, 24f, Math.max(24f, screenH - 24f));
            dispatchSwipe(cx, y1, cx, y2, SCROLL_SWIPE_MS);
            if (scrollAccX != 0 && !scrollFlushScheduled) {
                scrollFlushScheduled = true;
                mainHandler.postDelayed(flushScrollTask, SCROLL_THROTTLE_MS);
            }
        } else if (scrollAccX != 0) {
            int acc = scrollAccX;
            scrollAccX = 0;
            // Win32 HWHEEL convention: positive delta = scroll right (content moves left => finger swipes left, -X).
            // Phone sends hDelta = -accScrollX * 5, so negating acc restores natural finger swipe direction.
            float dx = clamp(-acc * 2.4f * scrollDir, -420f, 420f);
            if (Math.abs(dx) < 60f) {
                dx = dx > 0 ? 60f : -60f;
            }
            float cy = clamp(cursorY, 24f, Math.max(24f, screenH - 24f));
            float x1 = clamp(cursorX, 80f, Math.max(80f, screenW - 80f));
            if (x1 + dx < 24f) {
                x1 = clamp(24f - dx, 24f, Math.max(24f, screenW - 24f));
            } else if (x1 + dx > screenW - 24f) {
                x1 = clamp(screenW - 24f - dx, 24f, Math.max(24f, screenW - 24f));
            }
            float x2 = clamp(x1 + dx, 24f, Math.max(24f, screenW - 24f));
            dispatchSwipe(x1, cy, x2, cy, SCROLL_SWIPE_MS);
        }
    }

    public void handleGlobalNav(final String action) {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                if ("back".equals(action)) {
                    performGlobalAction(GLOBAL_ACTION_BACK);
                } else if ("home".equals(action)) {
                    performGlobalAction(GLOBAL_ACTION_HOME);
                } else if ("recents".equals(action)) {
                    performGlobalAction(GLOBAL_ACTION_RECENTS);
                }
            }
        });
    }

    public void handleText(final String text) {
        if (text == null || text.isEmpty()) {
            return;
        }
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                insertTextIntoFocusedNode(text);
            }
        });
    }

    public void handleKey(final int vk, final boolean shift, final boolean ctrl) {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                if (vk == 27) {
                    performGlobalAction(GLOBAL_ACTION_BACK);
                    return;
                }
                if (vk == 91 || vk == 92) {
                    performGlobalAction(GLOBAL_ACTION_HOME);
                    return;
                }
                AccessibilityNodeInfo node = findFocusedEditableNode();
                if (node == null) {
                    return;
                }
                try {
                    if (ctrl) {
                        if (vk == 65) { // Ctrl+A
                            CharSequence cur = getEditableText(node);
                            Bundle sel = new Bundle();
                            sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, 0);
                            sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, cur.length());
                            node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, sel);
                            return;
                        }
                        if (vk == 67) { // Ctrl+C
                            node.performAction(AccessibilityNodeInfo.ACTION_COPY);
                            return;
                        }
                        if (vk == 86) { // Ctrl+V
                            node.performAction(AccessibilityNodeInfo.ACTION_PASTE);
                            return;
                        }
                        if (vk == 88) { // Ctrl+X
                            node.performAction(AccessibilityNodeInfo.ACTION_CUT);
                            return;
                        }
                        return;
                    }
                    if (vk == 8) { // Backspace
                        applyBackspace(node);
                        return;
                    }
                    if (vk == 13) { // Enter
                        if (Build.VERSION.SDK_INT >= 30) {
                            boolean acted = node.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.getId());
                            if (acted) {
                                return;
                            }
                        }
                        if (node.isMultiLine()) {
                            insertTextIntoNode(node, "\n");
                        }
                        return;
                    }
                    String ch = mapVkToChar(vk, shift);
                    if (ch != null && !ch.isEmpty()) {
                        insertTextIntoNode(node, ch);
                    }
                } catch (Exception ignored) {
                } finally {
                    try { node.recycle(); } catch (Exception ignored) {}
                }
            }
        });
    }

    private AccessibilityNodeInfo findFocusedEditableNode() {
        try {
            AccessibilityNodeInfo focused = findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
            if (focused != null && focused.isEditable()) {
                return focused;
            }
            if (focused != null) {
                try { focused.recycle(); } catch (Exception ignored) {}
            }
            AccessibilityNodeInfo root = getRootInActiveWindow();
            if (root == null) {
                return null;
            }
            try {
                AccessibilityNodeInfo inRoot = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
                if (inRoot != null && inRoot.isEditable()) {
                    return inRoot;
                }
                if (inRoot != null) {
                    try { inRoot.recycle(); } catch (Exception ignored) {}
                }
            } finally {
                try { root.recycle(); } catch (Exception ignored) {}
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    private CharSequence getEditableText(AccessibilityNodeInfo node) {
        CharSequence t = node.getText();
        if (t == null) {
            return "";
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            if (node.isShowingHintText()) {
                return "";
            }
        }
        return t;
    }

    private void insertTextIntoFocusedNode(String insert) {
        AccessibilityNodeInfo node = findFocusedEditableNode();
        if (node == null) {
            return;
        }
        try {
            insertTextIntoNode(node, insert);
        } catch (Exception ignored) {
        } finally {
            try { node.recycle(); } catch (Exception ignored) {}
        }
    }

    private void insertTextIntoNode(AccessibilityNodeInfo node, String insert) {
        String cur = getEditableText(node).toString();
        int len = cur.length();
        int s = node.getTextSelectionStart();
        int e = node.getTextSelectionEnd();
        if (s < 0 || e < 0 || s > len || e > len) {
            s = len;
            e = len;
        }
        int start = Math.min(s, e);
        int end = Math.max(s, e);
        String next = cur.substring(0, start) + insert + cur.substring(end);
        int caret = start + insert.length();
        Bundle args = new Bundle();
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, next);
        node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
        Bundle sel = new Bundle();
        sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, caret);
        sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, caret);
        node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, sel);
    }

    private void applyBackspace(AccessibilityNodeInfo node) {
        String cur = getEditableText(node).toString();
        int len = cur.length();
        if (len == 0) {
            return;
        }
        int s = node.getTextSelectionStart();
        int e = node.getTextSelectionEnd();
        if (s < 0 || e < 0 || s > len || e > len) {
            s = len;
            e = len;
        }
        int start = Math.min(s, e);
        int end = Math.max(s, e);
        String next;
        int caret;
        if (end > start) {
            next = cur.substring(0, start) + cur.substring(end);
            caret = start;
        } else if (start > 0) {
            next = cur.substring(0, start - 1) + cur.substring(start);
            caret = start - 1;
        } else {
            return;
        }
        Bundle args = new Bundle();
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, next);
        node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
        Bundle sel = new Bundle();
        sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, caret);
        sel.putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, caret);
        node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, sel);
    }

    private static String mapVkToChar(int vk, boolean shift) {
        if (vk >= 65 && vk <= 90) {
            char c = (char) (shift ? vk : (vk + 32));
            return String.valueOf(c);
        }
        if (vk >= 48 && vk <= 57) {
            if (!shift) {
                return String.valueOf((char) vk);
            }
            String shifted = ")!@#$%^&*(";
            return String.valueOf(shifted.charAt(vk - 48));
        }
        if (vk >= 96 && vk <= 105) {
            return String.valueOf((char) ('0' + (vk - 96)));
        }
        if (vk == 32) return " ";
        if (vk == 9) return "\t";
        switch (vk) {
            case 186: return shift ? ":" : ";";
            case 187: return shift ? "+" : "=";
            case 188: return shift ? "<" : ",";
            case 189: return shift ? "_" : "-";
            case 190: return shift ? ">" : ".";
            case 191: return shift ? "?" : "/";
            case 192: return shift ? "~" : "`";
            case 219: return shift ? "{" : "[";
            case 220: return shift ? "|" : "\\";
            case 221: return shift ? "}" : "]";
            case 222: return shift ? "\"" : "'";
            default: return null;
        }
    }

    public void handleReleaseAll() {
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                leftDown = false;
                scrollAccX = 0;
                scrollAccY = 0;
                scrollFlushScheduled = false;
                pendingGesture = null;
                mainHandler.removeCallbacks(flushScrollTask);
                if (pointerView != null) {
                    pointerView.setPressedVisual(false);
                }
            }
        });
    }

    private void submitGesture(GestureDescription desc) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N || desc == null) {
            return;
        }
        if (gestureInFlight) {
            pendingGesture = desc;
            return;
        }
        gestureInFlight = true;
        try {
            boolean ok = dispatchGesture(desc, new GestureResultCallback() {
                @Override
                public void onCompleted(GestureDescription gestureDescription) {
                    onGestureFinished();
                }

                @Override
                public void onCancelled(GestureDescription gestureDescription) {
                    onGestureFinished();
                }
            }, mainHandler);
            if (!ok) {
                gestureInFlight = false;
            }
        } catch (Exception ignored) {
            gestureInFlight = false;
        }
    }

    private void onGestureFinished() {
        gestureInFlight = false;
        GestureDescription next = pendingGesture;
        pendingGesture = null;
        if (next != null) {
            submitGesture(next);
        } else if (scrollAccY != 0 || scrollAccX != 0) {
            flushAccumulatedScroll();
        }
    }

    private void dispatchTap(float x, float y, long durationMs) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N) {
            return;
        }
        refreshScreenSize();
        float cx = clamp(x, 1f, Math.max(1f, screenW - 2f));
        float cy = clamp(y, 1f, Math.max(1f, screenH - 2f));
        try {
            Path p = new Path();
            p.moveTo(cx, cy);
            GestureDescription.StrokeDescription stroke =
                    new GestureDescription.StrokeDescription(p, 0L, Math.max(20L, durationMs));
            submitGesture(new GestureDescription.Builder().addStroke(stroke).build());
        } catch (Exception ignored) {
        }
    }

    private void dispatchSwipe(float x1, float y1, float x2, float y2, long durationMs) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.N) {
            return;
        }
        refreshScreenSize();
        float sx1 = clamp(x1, 1f, Math.max(1f, screenW - 2f));
        float sy1 = clamp(y1, 1f, Math.max(1f, screenH - 2f));
        float sx2 = clamp(x2, 1f, Math.max(1f, screenW - 2f));
        float sy2 = clamp(y2, 1f, Math.max(1f, screenH - 2f));
        try {
            Path p = new Path();
            p.moveTo(sx1, sy1);
            p.lineTo(sx2, sy2);
            GestureDescription.StrokeDescription stroke =
                    new GestureDescription.StrokeDescription(p, 0L, Math.max(60L, durationMs));
            submitGesture(new GestureDescription.Builder().addStroke(stroke).build());
        } catch (Exception ignored) {
        }
    }

    private static float clamp(float v, float lo, float hi) {
        return Math.max(lo, Math.min(hi, v));
    }

    /** Clean high-contrast mouse arrow cursor overlay (zero external drawable dependency). */
    private static final class PointerOverlayView extends View {
        private final Paint fillPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint strokePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Path arrowPath = new Path();
        private boolean pressed = false;

        PointerOverlayView(android.content.Context ctx) {
            super(ctx);
            fillPaint.setStyle(Paint.Style.FILL);
            fillPaint.setColor(Color.WHITE);
            strokePaint.setStyle(Paint.Style.STROKE);
            strokePaint.setColor(Color.parseColor("#111827"));
            strokePaint.setStrokeWidth(3.2f);
            strokePaint.setStrokeJoin(Paint.Join.ROUND);

            // Standard arrow tip at (4, 4)
            arrowPath.moveTo(4f, 4f);
            arrowPath.lineTo(4f, 46f);
            arrowPath.lineTo(15f, 35f);
            arrowPath.lineTo(23f, 52f);
            arrowPath.lineTo(30f, 49f);
            arrowPath.lineTo(22f, 32f);
            arrowPath.lineTo(36f, 32f);
            arrowPath.close();
        }

        void setPressedVisual(boolean p) {
            if (pressed != p) {
                pressed = p;
                fillPaint.setColor(p ? Color.parseColor("#38BDF8") : Color.WHITE);
                invalidate();
            }
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            canvas.drawPath(arrowPath, fillPaint);
            canvas.drawPath(arrowPath, strokePaint);
        }
    }
}
