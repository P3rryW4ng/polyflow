package example.favorites;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

public final class HomePage {
    private static final String FAVORITES_TAB = "收藏";

    private final List<String> savedTitles;

    public HomePage(List<String> savedTitles) {
        this.savedTitles = new ArrayList<>(savedTitles);
    }

    public List<String> tabs() {
        return Collections.unmodifiableList(Arrays.asList("首页", FAVORITES_TAB));
    }

    public List<String> open(String tab) {
        if (FAVORITES_TAB.equals(tab)) {
            return FavoritesList.rows(savedTitles);
        }
        return Collections.singletonList("首页内容");
    }
}
