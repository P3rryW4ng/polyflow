package example.favorites;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

public class HomeFavoritesTest {
    @Test
    public void favoritesTabImmediatelyFollowsHomeTab() { // AC-01
        HomePage page = new HomePage(Collections.emptyList());

        List<String> tabs = page.tabs();

        assertTrue("首页后应有收藏 Tab", tabs.size() >= 2);
        assertEquals("首页", tabs.get(0));
        assertEquals("收藏", tabs.get(1));
    }

    @Test
    public void favoritesShowEverySavedTitleInSourceOrder() { // AC-02
        List<String> sourceTitles = Arrays.asList("第三篇", "第一篇", "第三篇", "第二篇");
        HomePage page = new HomePage(new ArrayList<>(sourceTitles));

        List<String> rows = page.open("收藏");

        assertEquals("收藏行数", sourceTitles.size(), rows.size());
        for (int index = 0; index < sourceTitles.size(); index++) {
            assertEquals("第 " + (index + 1) + " 行标题", sourceTitles.get(index), rows.get(index));
        }
        assertEquals("FavoritesList 展示行", sourceTitles,
                FavoritesList.rows(new ArrayList<>(sourceTitles)));
    }

    @Test
    public void favoritesShowZeroRowsForEmptySavedTitles() { // AC-03
        List<String> savedTitles = Collections.emptyList();
        HomePage page = new HomePage(savedTitles);

        assertEquals("收藏 Tab 行数", 0, page.open("收藏").size());
        assertEquals("FavoritesList 展示行数", 0, FavoritesList.rows(savedTitles).size());
    }

    @Test
    public void firstTabShowsHomeContentOnNewPage() { // AC-04
        HomePage page = new HomePage(Collections.singletonList("已收藏标题"));

        // JVM 用例通过公开导航接口验证首个 Tab 提供的内容。Activity 的启动与渲染由界面层验证。
        assertEquals(Collections.singletonList("首页内容"), page.open(page.tabs().get(0)));
    }

    @Test
    public void returningFromFavoritesShowsHomeContent() { // AC-05
        HomePage page = new HomePage(Collections.singletonList("已收藏标题"));

        assertEquals(Collections.singletonList("已收藏标题"), page.open("收藏"));
        assertEquals(Collections.singletonList("首页内容"), page.open("首页"));
    }
}
