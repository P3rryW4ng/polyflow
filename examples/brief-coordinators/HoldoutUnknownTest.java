package example.favorites;

import java.util.Arrays;
import java.util.Collections;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class HoldoutUnknownTest {
    @Test public void unknownNamesGiveNoRows() {
        HomePage page = new HomePage(Arrays.asList("乙", "甲"));
        assertEquals(Collections.emptyList(), page.open("尚未添加的页面"));
        assertEquals(Collections.emptyList(), page.open("missing-route"));
    }

    @Test public void unknownThenHomeRestoresOriginalRow() {
        HomePage page = new HomePage(Collections.emptyList());
        assertEquals(Collections.emptyList(), page.open("不存在的页面"));
        assertEquals(Collections.singletonList("首页内容"), page.open("首页"));
    }
}
