package example.favorites;

import java.util.ArrayList;
import java.util.List;

public final class FavoritesList {
    public static List<String> rows(List<String> savedTitles) {
        return new ArrayList<>(savedTitles);
    }
}
