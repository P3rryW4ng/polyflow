package example.mixedtabs;

import org.junit.Test;

import static org.junit.Assert.assertEquals;

public class HomeTabsTest {
    @Test public void existingSectionsKeepTheirOrderAndHeadings() {
        assertEquals("首页", HomeTabs.titles().get(0));
        assertEquals("发现", HomeTabs.titles().get(1));
        assertEquals("首页", HomeTabs.heading("首页"));
        assertEquals("发现", HomeTabs.heading("发现"));
    }

    @Test(expected = IllegalArgumentException.class)
    public void unknownSectionHasNoHeading() {
        HomeTabs.heading("未注册栏目");
    }
}
