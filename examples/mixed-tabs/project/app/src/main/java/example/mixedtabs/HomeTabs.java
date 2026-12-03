package example.mixedtabs;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;

public final class HomeTabs {
    private static final List<String> TITLES =
            Collections.unmodifiableList(Arrays.asList("首页", "发现"));

    private HomeTabs() {}

    public static List<String> titles() {
        return TITLES;
    }

    public static String heading(String title) {
        if (!TITLES.contains(title)) {
            throw new IllegalArgumentException("未知栏目");
        }
        return title;
    }
}
