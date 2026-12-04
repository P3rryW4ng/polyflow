package example.mixedtabs

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            ReadingHome(onGuide = {
                startActivity(Intent("example.mixedtabs.OPEN_GUIDE").setPackage(packageName))
            })
        }
    }
}
