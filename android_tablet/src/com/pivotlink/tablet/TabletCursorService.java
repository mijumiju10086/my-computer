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
import android.os.Handler;
import android.os.Looper;
import android.util.DisplayMetrics;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.view.accessibility.AccessibilityEvent;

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

    private boolean leftDown = false;
    private float downX = 0f;
    private float downY = 0f;
    private long downTs = 0L;

    private static final long SCROLL_SWIPE_MS = 85L;
    private static final long SCROLL_THROTTLE_MS = 115L;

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

    public void handleMove(final int dx, final int dy) {
        if (dx == 0 && dy == 0) {
            return;
        }
        mainHandler.post(new Runnable() {
            @Override
            public void run() {
                refreshScreenSize();
                // Comfortable pointer speed scaling for tablet screens
                cursorX = clamp(cursorX + dx * 1.35f, 2f, Math.max(2f, screenW - 3f));
                cursorY = clamp(cursorY + dy * 1.35f, 2f, Math.max(2f, screenH - 3f));
                updateOverlayPosition();
            }
        });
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
        if (scrollAccY != 0) {
            int acc = scrollAccY;
            scrollAccY = 0;
            // Positive wheel delta = scroll up (finger swipes down)
            float dy = clamp(acc * 2.2f, -380f, 380f);
            if (Math.abs(dy) < 40f) {
                dy = dy > 0 ? 40f : -40f;
            }
            float cx = clamp(cursorX, 20f, Math.max(20f, screenW - 20f));
            float y1 = clamp(cursorY, 80f, Math.max(80f, screenH - 80f));
            float y2 = clamp(y1 + dy, 20f, Math.max(20f, screenH - 20f));
            dispatchSwipe(cx, y1, cx, y2, SCROLL_SWIPE_MS);
            if (scrollAccX != 0 && !scrollFlushScheduled) {
                scrollFlushScheduled = true;
                mainHandler.postDelayed(flushScrollTask, SCROLL_THROTTLE_MS);
            }
        } else if (scrollAccX != 0) {
            int acc = scrollAccX;
            scrollAccX = 0;
            float dx = clamp(acc * 2.2f, -380f, 380f);
            if (Math.abs(dx) < 40f) {
                dx = dx > 0 ? 40f : -40f;
            }
            float cy = clamp(cursorY, 20f, Math.max(20f, screenH - 20f));
            float x1 = clamp(cursorX, 80f, Math.max(80f, screenW - 80f));
            float x2 = clamp(x1 + dx, 20f, Math.max(20f, screenW - 20f));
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
