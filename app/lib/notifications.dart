import 'dart:convert';
import 'dart:ui' show DartPluginRegistrant;

import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:workmanager/workmanager.dart';

import 'models.dart';
import 'state.dart';

const _taskName = 'check-alerts';
final _plugin = FlutterLocalNotificationsPlugin();

const _levelRank = {'info': 0, 'warning': 1, 'critical': 2};

Future<void> initNotifications() async {
  await _plugin.initialize(
    settings: const InitializationSettings(android: AndroidInitializationSettings('@mipmap/ic_launcher')),
  );
}

Future<bool> requestNotificationPermission() async {
  final granted = await _plugin
      .resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>()
      ?.requestNotificationsPermission();
  return granted ?? false;
}

/// 目前通知權限是否已授權（設定頁顯示用）
Future<bool> notificationPermissionGranted() async {
  try {
    final enabled = await _plugin
        .resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>()
        ?.areNotificationsEnabled();
    return enabled ?? false;
  } catch (_) {
    return false; // plugin 不可用（測試環境等）視為未授權，不讓設定頁崩潰
  }
}

/// 對齊後端每小時 :07 產出：第一次檢查排在下一個 :10
Duration _delayToNextCheck() {
  final now = DateTime.now();
  var next = DateTime(now.year, now.month, now.day, now.hour, 10);
  if (!next.isAfter(now)) next = next.add(const Duration(hours: 1));
  return next.difference(now);
}

/// 每小時在背景檢查一次新警示（Android 最短間隔 15 分鐘，系統可能延後執行）
Future<void> scheduleBackgroundCheck(AppSettings s) async {
  await Workmanager().initialize(callbackDispatcher);
  if (!s.notifyEnabled || s.source == DataSource.demo) {
    await Workmanager().cancelByUniqueName(_taskName);
    return;
  }
  // 設定沒變時用 keep，避免每次開 App 都重置每小時計時、把檢查一直往後推
  final prefs = await SharedPreferences.getInstance();
  // Token 狀態（讀取失敗/匿名/有 Token）納入簽名：狀態改變時要更新排程，背景檢查才會以新狀態重試
  final tokenState = s.ghToken.isNotEmpty ? 'token' : (s.ghTokenLoadFailed ? 'loadFailed' : 'anon');
  final sig =
      '${s.source.name}|${s.notifyLevel}|${s.ghOwner}/${s.ghRepo}@${s.ghBranch}|${s.customUrl}|$tokenState';
  final unchanged = prefs.getString('bg_schedule_sig') == sig;
  await Workmanager().registerPeriodicTask(
    _taskName,
    _taskName,
    frequency: const Duration(hours: 1),
    initialDelay: _delayToNextCheck(),
    constraints: Constraints(networkType: NetworkType.connected),
    existingWorkPolicy:
        unchanged ? ExistingPeriodicWorkPolicy.keep : ExistingPeriodicWorkPolicy.update,
    backoffPolicy: BackoffPolicy.exponential,
    backoffPolicyDelay: const Duration(minutes: 10),
  );
  await prefs.setString('bg_schedule_sig', sig);
}

@pragma('vm:entry-point')
void callbackDispatcher() {
  Workmanager().executeTask((task, inputData) async {
    WidgetsFlutterBinding.ensureInitialized();
    DartPluginRegistrant.ensureInitialized();
    try {
      await initNotifications();
      await checkNewAlerts();
      return true;
    } catch (e) {
      // 記錄最後錯誤供設定頁顯示，避免背景失敗無聲無息
      try {
        final prefs = await SharedPreferences.getInstance();
        await prefs.setString('bg_last_error', '$e');
        await prefs.setString('bg_last_error_at', DateTime.now().toIso8601String());
      } catch (_) {}
      return false; // 暫時性失敗（網路等）交給 WorkManager 以 backoff 重試
    }
  });
}

/// 下載最新資料，對「還沒通知過」且等級夠高的警示發通知。
/// 第一次執行只記錄、不通知，避免一次跳出一大堆。
Future<int> checkNewAlerts({bool notify = true}) async {
  final s = await AppSettings.load();
  if (s.source == DataSource.demo) return 0;
  final body = await DataService.fetchRemote(s, 'latest');
  final latest = Latest.fromJson(jm(jsonDecode(body)));
  final prefs = await SharedPreferences.getInstance();
  final first = !prefs.containsKey('notified_ids');
  final seen = (prefs.getStringList('notified_ids') ?? []).toSet();
  final minRank = _levelRank[s.notifyLevel] ?? 1;
  var sent = 0;
  for (final a in latest.alerts) {
    if (seen.contains(a.id)) continue;
    // 低於門檻的警示不標記 seen：之後把等級調低時還能補通知
    if (!first && notify && (_levelRank[a.level] ?? 0) < minRank) continue;
    seen.add(a.id);
    if (first || !notify) continue;
    await _plugin.show(
      id: stableHash(a.id) & 0x7fffffff,
      title: a.title,
      body: a.body,
      notificationDetails: NotificationDetails(
        android: AndroidNotificationDetails(
          'alerts',
          '股市警示',
          channelDescription: '重大新聞、大盤與自選股異動',
          importance: a.level == 'critical' ? Importance.high : Importance.defaultImportance,
          priority: a.level == 'critical' ? Priority.high : Priority.defaultPriority,
        ),
      ),
    );
    sent++;
  }
  // 只保留目前警示清單裡的 id（舊警示不會再出現，不需要無限累積）
  final currentIds = latest.alerts.map((a) => a.id).toSet();
  await prefs.setStringList('notified_ids', seen.intersection(currentIds).toList());
  // 記錄背景檢查成功時間並清除舊錯誤，設定頁據此顯示狀態
  await prefs.setString('bg_last_success', DateTime.now().toIso8601String());
  await prefs.remove('bg_last_error');
  await prefs.remove('bg_last_error_at');
  return sent;
}
