package example.probe;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Context;
import android.os.Bundle;
import java.util.ArrayList;
import java.util.List;
import org.json.JSONArray;

/** Runs only inside the test APK. Both operations resolve public methods on the installed app. */
public final class StoreProbe extends Instrumentation {
    private String operation;
    private String titles;

    @Override public void onCreate(Bundle args) {
        super.onCreate(args);
        operation = args.getString("operation");
        titles = args.getString("titles");
        start();
    }

    @Override public void onStart() {
        Bundle result = new Bundle();
        try {
            Context app = getTargetContext();
            Class<?> type = app.getClassLoader().loadClass("example.favorites.FavoritesStore");
            Object store = type.getConstructor(Context.class).newInstance(app);
            if ("write".equals(operation)) {
                JSONArray input = new JSONArray(titles);
                List<String> values = new ArrayList<>();
                for (int i = 0; i < input.length(); i++) values.add(input.getString(i));
                type.getMethod("replaceTitles", List.class).invoke(store, values);
            } else if (!"read".equals(operation)) {
                throw new IllegalArgumentException("Unknown operation");
            }
            List<?> stored = (List<?>) type.getMethod("readTitles").invoke(store);
            result.putString("titles", new JSONArray(stored).toString());
            finish(Activity.RESULT_OK, result);
        } catch (Exception e) {
            result.putString("failure", e.toString());
            finish(Activity.RESULT_CANCELED, result);
        }
    }
}
