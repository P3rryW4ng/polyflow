package example.favorites;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

public final class FavoritesList {
    public static List<String> rows(List<String> savedTitles) {
        if (savedTitles == null || savedTitles.isEmpty()) {
            return Collections.emptyList();
        }
        return Collections.unmodifiableList(new ArrayList<>(savedTitles));
    }
}
