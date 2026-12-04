package example.favorites;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class HoldoutFavoritesTest {
    @Test public void initialHomeAndTabOrder() {
        HomePage page = new HomePage(Collections.emptyList());
        assertEquals(Arrays.asList("首页", "收藏"), page.tabs());
        assertEquals(Collections.singletonList("首页内容"), page.open(page.tabs().get(0)));
    }

    @Test public void preservesTitlesOrderAndMultiplicity() {
        List<String> titles = Arrays.asList("乙", "甲", "乙");
        assertEquals(titles, new HomePage(titles).open("收藏"));
    }

    @Test public void emptyCollectionHasZeroRows() {
        assertEquals(Collections.emptyList(), new HomePage(Collections.emptyList()).open("收藏"));
    }

    @Test public void switchingBackRestoresHome() {
        HomePage page = new HomePage(Collections.singletonList("乙"));
        assertEquals(Collections.singletonList("乙"), page.open("收藏"));
        assertEquals(Collections.singletonList("首页内容"), page.open("首页"));
    }
}
