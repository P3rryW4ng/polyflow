package example.favorites;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

public final class HomePage {
    private final List<String> savedTitles;

    public HomePage(List<String> savedTitles) {
        this.savedTitles = new ArrayList<>(savedTitles);
    }

    public List<String> tabs() {
        return Collections.singletonList("首页");
    }

    public List<String> open(String tab) {
        return Collections.singletonList("首页内容");
    }
}
