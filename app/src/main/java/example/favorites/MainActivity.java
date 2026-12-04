package example.favorites;

import android.app.Activity;
import android.os.Bundle;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ListView;
import java.util.Arrays;
import java.util.List;

public class MainActivity extends Activity {
    private final HomePage page = new HomePage(Arrays.asList("山海集", "星图"));
    private ListView list;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout root = new LinearLayout(this);
        root.setFitsSystemWindows(true);
        root.setOrientation(LinearLayout.VERTICAL);
        LinearLayout tabs = new LinearLayout(this);
        root.addView(tabs);
        list = new ListView(this);
        root.addView(list);
        for (String title : page.tabs()) {
            Button button = new Button(this);
            button.setText(title);
            button.setOnClickListener(v -> show(page.open(title)));
            tabs.addView(button);
        }
        setContentView(root);
        show(page.open("首页"));
    }

    private void show(List<String> rows) {
        list.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_list_item_1, rows));
    }
}
