package example.favorites;

import java.util.Collections;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class HomeRegressionTest {
    @Test public void homeStillShowsOriginalContent() {
        HomePage page = new HomePage(Collections.emptyList());
        assertEquals("首页", page.tabs().get(0));
        assertEquals(Collections.singletonList("首页内容"), page.open("首页"));
    }
}
