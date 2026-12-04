package example.favorites;

import java.util.Arrays;
import java.util.Collections;
import org.junit.Test;

import static org.junit.Assert.assertEquals;

public class HomeFavoritesCountTest {
    @Test
    public void showsOneFavoriteBelowHomeContent() {
        HomePage page = new HomePage(Collections.singletonList("旅行笔记"));

        assertEquals(Arrays.asList("首页内容", "已收藏 1 项"), page.open("首页"));
    }

    @Test
    public void showsCountForTwoSavedItems() {
        HomePage page = new HomePage(Arrays.asList("旅行笔记", "阅读清单"));

        assertEquals(Arrays.asList("首页内容", "已收藏 2 项"), page.open("首页"));
    }

    @Test
    public void countsAllThreeSavedItemsWhenTwoShareATitle() {
        HomePage page = new HomePage(Arrays.asList("旅行笔记", "阅读清单", "旅行笔记"));

        assertEquals(Arrays.asList("首页内容", "已收藏 3 项"), page.open("首页"));
    }

    @Test
    public void showsOnlyOriginalHomeContentWhenNoItemsAreSaved() {
        HomePage page = new HomePage(Collections.emptyList());

        assertEquals(Collections.singletonList("首页内容"), page.open("首页"));
    }
}
