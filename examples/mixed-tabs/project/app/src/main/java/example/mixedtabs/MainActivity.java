package example.mixedtabs;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

public final class MainActivity extends Activity {
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.screen_home);
        TextView heading = findViewById(R.id.heading);
        LinearLayout tabs = findViewById(R.id.tabs);
        for (String title : HomeTabs.titles()) {
            Button button = (Button) getLayoutInflater().inflate(R.layout.tab_button, tabs, false);
            button.setText(title);
            button.setOnClickListener(view -> heading.setText(HomeTabs.heading(title)));
            tabs.addView(button);
        }
        heading.setText(HomeTabs.heading(HomeTabs.titles().get(0)));
        findViewById(R.id.guide).setOnClickListener(view ->
                startActivity(new Intent("example.mixedtabs.OPEN_GUIDE").setPackage(getPackageName())));
    }
}
