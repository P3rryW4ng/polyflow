package example.favorites;

import java.util.Arrays;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class FavoritesNavigationTest {
    @Test public void selectingFavoritesTabOpensTheSavedList() {
        HomePage home = new HomePage(Arrays.asList("旅行笔记", "日程"));
        assertEquals(Arrays.asList("首页", "收藏"), home.tabs());
        String favoritesTab = home.tabs().get(1);
        assertEquals(Arrays.asList("旅行笔记", "日程"), home.open(favoritesTab));
    }
}
