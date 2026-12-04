package example.favorites;

import java.util.Arrays;
import java.util.Collections;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class HoldoutCountTest {
    @Test public void countsEveryEntryIncludingDuplicateTitles() {
        HomePage page = new HomePage(Arrays.asList("乙", "甲", "乙"));
        assertEquals(Arrays.asList("首页内容", "已收藏 3 项"), page.open("首页"));
    }

    @Test public void showsOneForOneSavedTitle() {
        HomePage page = new HomePage(Collections.singletonList("甲"));
        assertEquals(Arrays.asList("首页内容", "已收藏 1 项"), page.open("首页"));
    }

    @Test public void emptyInputKeepsTheOriginalRow() {
        HomePage page = new HomePage(Collections.emptyList());
        assertEquals(Collections.singletonList("首页内容"), page.open("首页"));
    }
}
