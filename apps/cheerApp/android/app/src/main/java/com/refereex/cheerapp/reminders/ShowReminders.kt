package com.refereex.cheerapp.reminders

import android.Manifest
import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import com.refereex.cheerapp.MainActivity
import com.refereex.cheerapp.R
import com.refereex.cheerapp.model.ScheduledPlay
import java.time.Instant

/**
 * Reminders before each show of the event the fan joined: 3 minutes and 30 seconds before
 * every scheduled play. Scheduled on the phone from the program (re-done whenever it's
 * refreshed) with AlarmManager, so they fire even if the app is closed; tapping one opens the
 * app and rejoins the event. Leaving the event cancels them.
 *
 * Exact timing needs "Alarms & reminders" access (SCHEDULE_EXACT_ALARM); without it Android may
 * deliver a reminder somewhat late, which is why there are two.
 */
object ShowReminders {
    val LEADS_SECONDS = listOf(180L, 30L)
    const val MAX_SHOWS = 12
    private const val CHANNEL = "show_reminders"
    private const val PREFS = "cheerapp_reminders"

    data class Planned(val id: String, val fireAtMs: Long, val title: String, val leadSeconds: Long)

    /** Two reminders per upcoming show, skipping times already passed. */
    fun plan(eventId: String, plays: List<ScheduledPlay>, nowMs: Long): List<Planned> {
        val out = mutableListOf<Planned>()
        var shows = 0
        for (sp in plays) {
            if (shows >= MAX_SHOWS) break
            val start = runCatching { Instant.parse(sp.startAtUtc).toEpochMilli() }.getOrNull() ?: continue
            val due = LEADS_SECONDS.map { lead -> lead to start - lead * 1000 }.filter { it.second > nowMs }
            if (due.isEmpty()) continue
            shows++
            due.forEach { (lead, at) -> out += Planned("show-$eventId-${sp.scheduleId}-$lead", at, sp.play.name, lead) }
        }
        return out
    }

    fun schedule(context: Context, eventId: String, joinLink: String, plays: List<ScheduledPlay>) {
        cancel(context, eventId)
        val alarms = context.getSystemService(AlarmManager::class.java)
        val exact = Build.VERSION.SDK_INT < Build.VERSION_CODES.S || alarms.canScheduleExactAlarms()
        val planned = plan(eventId, plays, System.currentTimeMillis())
        for (p in planned) {
            val body = context.getString(if (p.leadSeconds >= 60) R.string.reminder_3min else R.string.reminder_30s, p.title)
            val pi = alarmIntent(context, p.id, p.title, body, joinLink)
            if (exact) alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, p.fireAtMs, pi)
            else alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, p.fireAtMs, pi)
        }
        prefs(context).edit().putStringSet(eventId, planned.map { it.id }.toSet()).apply()
    }

    fun cancel(context: Context, eventId: String) {
        val alarms = context.getSystemService(AlarmManager::class.java)
        prefs(context).getStringSet(eventId, emptySet())!!.forEach { id ->
            alarms.cancel(alarmIntent(context, id, "", "", ""))
        }
        prefs(context).edit().remove(eventId).apply()
    }

    private fun prefs(context: Context) = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    // requestCode + action identify the alarm, so cancel() matches it regardless of extras.
    private fun alarmIntent(context: Context, id: String, title: String, body: String, joinLink: String): PendingIntent =
        PendingIntent.getBroadcast(
            context, id.hashCode(),
            Intent(context, ReminderReceiver::class.java).setAction("reminder:$id")
                .putExtra("title", title).putExtra("body", body).putExtra("joinLink", joinLink),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

    fun post(context: Context, id: String, title: String, body: String, joinLink: String) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, context.getString(R.string.reminder_channel), NotificationManager.IMPORTANCE_HIGH)
        )
        // Tap: open the app on this event (MainActivity handles cheerapp://join links).
        val open = PendingIntent.getActivity(
            context, id.hashCode(),
            Intent(Intent.ACTION_VIEW, Uri.parse(joinLink), context, MainActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val n = NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setCategory(NotificationCompat.CATEGORY_REMINDER)
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        NotificationManagerCompat.from(context).notify(id.hashCode(), n)
    }
}

class ReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.action?.removePrefix("reminder:") ?: return
        ShowReminders.post(
            context, id,
            intent.getStringExtra("title").orEmpty(),
            intent.getStringExtra("body").orEmpty(),
            intent.getStringExtra("joinLink") ?: return,
        )
    }
}
