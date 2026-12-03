package example.favorites;

import java.util.Arrays;
import java.util.Collections;
import org.junit.Test;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

public class FavoritesListTest {
    @Test public void displaysSavedTitlesInSourceOrder() {
        assertEquals(Arrays.asList("山海集", "星图"),
                FavoritesList.rows(Arrays.asList("山海集", "星图")));
    }

    @Test public void emptyCollectionHasNoRows() {
        assertTrue(FavoritesList.rows(Collections.emptyList()).isEmpty());
    }
}
