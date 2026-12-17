package com.refereex.cheerapp

import android.content.Intent
import android.os.Bundle
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.LifecycleOwner
import com.refereex.cheerapp.net.JoinLink
import com.refereex.cheerapp.ui.CheerTheme
import com.refereex.cheerapp.ui.Root
import com.refereex.cheerapp.ui.ShowViewModel

/** AppCompatActivity (not ComponentActivity) because per-app language switching
 * (AppCompatDelegate.setApplicationLocales) silently does nothing without one. */
class MainActivity : AppCompatActivity() {
    private val vm: ShowViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        runCatching {
            val info = packageManager.getPackageInfo(packageName, 0)
            com.refereex.cheerapp.model.DeviceDescription.appVersion = "${info.versionName} (${info.longVersionCode})"
        }
        // Always-dark UI: force light system-bar icons regardless of the phone's theme.
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
        )
        // Only on a fresh launch: a recreate (e.g. language switch) must not re-join.
        if (savedInstanceState == null) handleIntent(intent)

        lifecycle.addObserver(object : DefaultLifecycleObserver {
            override fun onStop(owner: LifecycleOwner) {
                if (!isChangingConfigurations) vm.onBackgrounded()
            }
            override fun onStart(owner: LifecycleOwner) = vm.onForegrounded()
        })

        setContent { CheerTheme { Root(vm) } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    private fun handleIntent(intent: Intent?) {
        JoinLink.fromUri(intent?.data)?.let(vm::join)
    }
}
