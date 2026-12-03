package example.favorites;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

public final class HomePage {
    private final List<String> savedTitles;

    public HomePage(List<String> savedTitles) {
        this.savedTitles = new ArrayList<>(savedTitles);
    }

    public List<String> tabs() {
        return Arrays.asList("首页", "收藏");
    }

    public List<String> open(String tab) {
        if ("收藏".equals(tab)) {
            return FavoritesList.rows(savedTitles);
        }
        return Collections.singletonList("首页内容");
    }
}
