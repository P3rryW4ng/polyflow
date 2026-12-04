package example.favorites;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Collections;
import java.util.List;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public final class CountNavigationProbe {
    private void checkTabs(String label, List<String> savedTitles) {
        List<String> tabs = new HomePage(savedTitles).tabs();
        List<String> encoded = new ArrayList<>();
        for (String tab : tabs) {
            encoded.add(Base64.getEncoder().encodeToString(tab.getBytes(StandardCharsets.UTF_8)));
        }
        System.out.println("observed-tabs/" + label + "/" + String.join(",", encoded));
        assertEquals(Collections.singletonList("首页"), tabs);
    }

    @Test public void emptySavedTitles() {
        checkTabs("empty", Collections.emptyList());
    }

    @Test public void populatedSavedTitles() {
        checkTabs("populated", Collections.singletonList("样例标题"));
    }
}
