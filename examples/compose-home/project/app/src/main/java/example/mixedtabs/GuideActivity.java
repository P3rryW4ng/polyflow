package example.mixedtabs;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.TextView;

public final class GuideActivity extends Activity {
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        setContentView(R.layout.screen_guide);
        Button toggle = findViewById(R.id.guide_toggle);
        TextView detail = findViewById(R.id.guide_detail);
        toggle.setOnClickListener(view -> {
            boolean expand = detail.getVisibility() != View.VISIBLE;
            detail.setVisibility(expand ? View.VISIBLE : View.GONE);
            toggle.setText(expand ? "收起说明" : "展开说明");
        });
    }
}
