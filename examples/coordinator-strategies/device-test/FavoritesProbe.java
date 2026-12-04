package example.probe;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Rect;
import android.os.Bundle;
import android.os.SystemClock;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.Button;
import android.widget.ListView;
import android.widget.TextView;

import example.favorites.HomePage;
import example.favorites.MainActivity;

import java.io.FileOutputStream;
import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import org.json.JSONArray;
import org.json.JSONObject;

public final class FavoritesProbe extends Instrumentation {
    private List<String> titles;
    private String scenario;

    @Override public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        scenario = arguments.getString("scenario");
        titles = "empty".equals(scenario) ? Collections.emptyList() : Arrays.asList("Zeta", "Alpha", "Mango");
        start();
    }

    @Override public void callActivityOnCreate(Activity activity, Bundle state) {
        if (activity instanceof MainActivity) {
            try {
                Field source = MainActivity.class.getDeclaredField("page");
                source.setAccessible(true);
                source.set(activity, new HomePage(titles));
            } catch (ReflectiveOperationException error) {
                throw new IllegalStateException("Could not inject the fixture before onCreate", error);
            }
        }
        super.callActivityOnCreate(activity, state);
    }

    private static <T extends View> List<T> find(View view, Class<T> type) {
        List<T> found = new ArrayList<>();
        if (type.isInstance(view)) found.add(type.cast(view));
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int i = 0; i < group.getChildCount(); i++) found.addAll(find(group.getChildAt(i), type));
        }
        return found;
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static boolean visible(View view) {
        return view.isShown() && view.getGlobalVisibleRect(new Rect());
    }

    private static List<String> displayedRows(ListView list) {
        List<String> rows = new ArrayList<>();
        for (int i = 0; i < list.getChildCount(); i++) {
            View child = list.getChildAt(i);
            if (visible(child)) rows.add(((TextView) child).getText().toString());
        }
        return rows;
    }

    private void tap(Rect bounds) {
        long down = SystemClock.uptimeMillis();
        for (int action : new int[]{MotionEvent.ACTION_DOWN, MotionEvent.ACTION_UP}) {
            MotionEvent event = MotionEvent.obtain(down, SystemClock.uptimeMillis(), action, bounds.centerX(), bounds.centerY(), 0);
            event.setSource(InputDevice.SOURCE_TOUCHSCREEN);
            sendPointerSync(event);
            event.recycle();
        }
        waitForIdleSync();
    }

    private Bitmap captureAfterDraw(View root, List<String> expected) throws Exception {
        CountDownLatch committed = new CountDownLatch(1);
        runOnMainSync(() -> {
            root.getViewTreeObserver().registerFrameCommitCallback(committed::countDown);
            root.invalidate();
        });
        check(committed.await(5, TimeUnit.SECONDS), "No committed window frame after the tap");
        getUiAutomation().waitForIdle(350, 5000);
        AccessibilityNodeInfo window = getUiAutomation().getRootInActiveWindow();
        check(window != null, "Missing displayed accessibility window");
        for (String text : expected) {
            boolean visible = false;
            for (AccessibilityNodeInfo node : window.findAccessibilityNodeInfosByText(text)) {
                if (node.isVisibleToUser() && text.equals(String.valueOf(node.getText()))) visible = true;
            }
            check(visible, "Text not on the displayed screen: " + text);
        }
        Bitmap previous = getUiAutomation().takeScreenshot();
        for (int attempt = 0; attempt < 8; attempt++) {
            SystemClock.sleep(150);
            Bitmap current = getUiAutomation().takeScreenshot();
            check(previous != null && current != null, "Missing display capture");
            // Compare the application content, excluding the system clock and gesture bar.
            int top = current.getHeight() / 10;
            int height = current.getHeight() * 8 / 10;
            Bitmap first = Bitmap.createBitmap(previous, 0, top, current.getWidth(), height);
            Bitmap second = Bitmap.createBitmap(current, 0, top, current.getWidth(), height);
            if (first.sameAs(second)) return current;
            previous = current;
        }
        throw new AssertionError("The content did not settle across two screen captures");
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        try {
            check("saved".equals(scenario) || "empty".equals(scenario), "Unknown scenario");
            Intent intent = new Intent(getTargetContext(), MainActivity.class);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK);
            Activity activity = startActivitySync(intent);
            waitForIdleSync();
            View root = activity.getWindow().getDecorView();
            ListView list = find(root, ListView.class).get(0);
            Rect favorite = new Rect();
            List<String> navigation = new ArrayList<>();
            List<String> home = new ArrayList<>();
            runOnMainSync(() -> {
                home.addAll(displayedRows(list));
                for (Button button : find(root, Button.class)) {
                    String label = button.getText().toString();
                    navigation.add(label);
                    if (label.equals("收藏")) button.getGlobalVisibleRect(favorite);
                }
            });
            check(home.equals(Collections.singletonList("首页内容")), "Wrong initial screen: " + home);
            check(navigation.equals(Arrays.asList("首页", "发现", "我的", "收藏")) && !favorite.isEmpty(), "Wrong navigation: " + navigation);
            tap(favorite);
            List<String> rows = new ArrayList<>();
            boolean[] shown = new boolean[1];
            int[] count = new int[1];
            String[] label = new String[1];
            runOnMainSync(() -> {
                rows.addAll(displayedRows(list));
                TextView empty = (TextView) list.getEmptyView();
                shown[0] = visible(empty);
                label[0] = empty.getText().toString();
                count[0] = list.getAdapter().getCount();
            });
            check(rows.equals(titles) && count[0] == titles.size(), "Rows: " + rows + ", adapter: " + count[0]);
            check(shown[0] == titles.isEmpty() && label[0].equals("暂无收藏"), "Unexpected empty state: " + label[0]);
            Bitmap image = captureAfterDraw(root, titles.isEmpty() ? Collections.singletonList("暂无收藏") : titles);
            try (FileOutputStream stream = getTargetContext().openFileOutput("probe-" + scenario + ".png", 0)) {
                check(image != null && image.compress(Bitmap.CompressFormat.PNG, 100, stream), "No screenshot");
            }
            JSONObject data = new JSONObject().put("input_titles", new JSONArray(titles))
                    .put("tab_order", new JSONArray(navigation)).put("home_visible_rows", new JSONArray(home))
                    .put("adapter_count", count[0]).put("visible_rows", new JSONArray(rows))
                    .put("empty_text", label[0]).put("empty_visible", shown[0]).put("touch_target", "收藏");
            result.putString("observation", data.toString());
            finish(Activity.RESULT_OK, result);
        } catch (Throwable error) {
            result.putString("failure", error.toString());
            finish(Activity.RESULT_CANCELED, result);
        }
    }
}
