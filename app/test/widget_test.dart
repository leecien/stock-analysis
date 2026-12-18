import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:stock_ai/main.dart';
import 'package:stock_ai/models.dart';
import 'package:stock_ai/pages/accuracy_page.dart';
import 'package:stock_ai/pages/alerts_page.dart';
import 'package:stock_ai/pages/deep_page.dart';
import 'package:stock_ai/pages/history_page.dart';
import 'package:stock_ai/pages/news_page.dart';
import 'package:stock_ai/pages/settings_page.dart';
import 'package:stock_ai/pages/themes_page.dart';
import 'package:stock_ai/state.dart';
import 'package:stock_ai/widgets.dart';

HistoryData _demoHistory() =>
    HistoryData.fromJson(jm(jsonDecode(File('assets/demo/history.json').readAsStringSync())));

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  reliabilityTests();
  test('示範資料可以完整解析', () {
    final latest = Latest.fromJson(jm(jsonDecode(File('assets/demo/latest.json').readAsStringSync())));
    expect(latest.us.indices, isNotEmpty);
    expect(latest.tw.indices, isNotEmpty);
    expect(latest.themes.length, greaterThan(10));
    expect(latest.watchlist, isNotEmpty);
    expect(latest.news, isNotEmpty);
    expect(latest.deep, isNotNull);
    // 最後更新時間：示範資料要有 updated_at，各卡片模型都要解析得到
    expect(latest.updatedAt, isNotEmpty);
    expect(latest.updatedAt, latest.generatedAt);
    expect(latest.us.updatedAt, isNotEmpty);
    expect(latest.tw.updatedAt, isNotEmpty);
    expect(latest.watchlist.first.updatedAt, latest.watchlist.first.snap.date);
    expect(latest.themes.first.updatedAt, isNotEmpty);
    // 主題 updated_at 為最新一則相關新聞時間；沒有相關新聞時為空，不可退回產生時間
    for (final t in latest.themes) {
      if (t.news24h > 0) expect(t.updatedAt, isNotEmpty, reason: t.id);
      if (t.updatedAt.isEmpty) expect(t.news24h, 0, reason: t.id);
    }
    expect(latest.deep!.updatedAt, latest.deep!.generatedAt);
    expect(fmtUpdatedAt('2026-12-18'), contains('資料日期'));
    expect(fmtUpdatedAt(latest.updatedAt), contains('最後更新'));
    expect(fmtUpdatedAt(''), '');
    final history = _demoHistory();
    expect(history.events.length, greaterThan(50));
    expect(history.events.any((e) => e.title.contains('雷曼')), isTrue);
  });

  test('ThemeItem 的 updated_at 為 null 時解析為空字串', () {
    final noNews = ThemeItem.fromJson({'id': 'x', 'news_24h': 0, 'updated_at': null});
    expect(noNews.updatedAt, '');
    final withNews = ThemeItem.fromJson({'id': 'y', 'news_24h': 1, 'updated_at': '2026-12-18T09:00:00Z'});
    expect(withNews.updatedAt, '2026-12-18T09:00:00Z');
  });

  testWidgets('UpdatedAtText 沒有時間時依 emptyText 決定顯示內容', (tester) async {
    await tester.pumpWidget(const MaterialApp(
      home: UpdatedAtText('', emptyText: '近 24 小時沒有相關新聞'),
    ));
    expect(find.text('近 24 小時沒有相關新聞'), findsOneWidget);

    await tester.pumpWidget(const MaterialApp(home: UpdatedAtText('')));
    expect(find.byType(Text), findsNothing);

    // 有時間時顯示時間，不顯示 emptyText
    await tester.pumpWidget(const MaterialApp(
      home: UpdatedAtText('2026-12-18T09:00:00Z', emptyText: '近 24 小時沒有相關新聞'),
    ));
    expect(find.textContaining('最後更新'), findsOneWidget);
    expect(find.text('近 24 小時沒有相關新聞'), findsNothing);
  });

  testWidgets('首頁顯示大盤，切換各分頁不會出錯', (tester) async {
    tester.view.physicalSize = const Size(1080, 2340);
    tester.view.devicePixelRatio = 2.75;
    addTearDown(tester.view.reset);
    SharedPreferences.setMockInitialValues({});
    final state = AppState();
    await tester.pumpWidget(AppScope(state: state, child: const StockApp()));
    await tester.runAsync(state.init);
    state.history = _demoHistory(); // 測試環境不經過 rootBundle 載入大檔
    await tester.pumpAndSettle();

    expect(find.text('股票 AI 分析'), findsOneWidget);
    expect(find.textContaining('最後更新'), findsWidgets);
    expect(find.text('美股'), findsWidgets);
    await tester.scrollUntilVisible(find.text('台股'), 300, scrollable: find.byType(Scrollable).first);
    expect(find.text('台股'), findsWidgets);

    for (final label in ['熱門', '產業', '自選', '總覽']) {
      await tester.tap(find.text(label).last);
      await tester.pumpAndSettle();
    }

    // 自選股詳細頁
    await tester.tap(find.text('自選'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('台積電').first);
    await tester.pumpAndSettle();
    expect(find.text('AI 判斷'), findsOneWidget);
  });

  testWidgets('歷史事件頁', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final state = AppState();
    await tester.runAsync(state.init);
    state.history = _demoHistory();
    await tester.pumpWidget(AppScope(state: state, child: const MaterialApp(home: HistoryPage())));
    await tester.pumpAndSettle();
    expect(find.text('20 年歷史事件'), findsOneWidget);
    await tester.tap(find.text('各類統計'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('修正波段'));
    await tester.pumpAndSettle();
  });

  testWidgets('所有詳細頁都能正常顯示（手機尺寸）', (tester) async {
    tester.view.physicalSize = const Size(1080, 2340);
    tester.view.devicePixelRatio = 2.75;
    addTearDown(tester.view.reset);
    SharedPreferences.setMockInitialValues({});
    final state = AppState();
    await tester.runAsync(state.init);
    state.history = _demoHistory();
    final l = state.latest!;
    final h = state.history!;
    final pages = <Widget>[
      ThemeDetailPage(l.themes.first),
      NewsDetailPage(l.news.firstWhere((n) => l.analogFor(n.id) != null, orElse: () => l.news.first)),
      KeywordNewsPage(l.keywords.first.keyword),
      const DeepPage(),
      const AccuracyPage(),
      const AlertsPage(),
      const SettingsPage(),
      EventDetailPage(h.events.firstWhere((e) => e.source == 'seed'), h.forwardDays),
    ];
    for (final p in pages) {
      await tester.pumpWidget(AppScope(state: state, child: MaterialApp(home: p)));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull, reason: p.runtimeType.toString());
    }
  });
}


void reliabilityTests() {
  group('資料驗證與快取防禦', () {
    test('latestValidationError 擋下壞結構', () {
      expect(latestValidationError({}), isNotNull);
      expect(latestValidationError({'schema_version': 1, 'markets': {}}), isNotNull);
      final good = {
        'schema_version': 1,
        'markets': {
          'us': {'indices': [{'symbol': '^GSPC'}]},
          'tw': {'indices': [{'symbol': '^TWII'}]},
        },
      };
      expect(latestValidationError(good), isNull);
    });

    test('stableHash 跨呼叫一致且不同字串不同值', () {
      expect(stableHash('alert-1'), stableHash('alert-1'));
      expect(stableHash('alert-1'), isNot(stableHash('alert-2')));
    });

    test('cacheKey 依來源不同', () {
      final a = AppSettings(source: DataSource.github, ghRepo: 'a');
      final b = AppSettings(source: DataSource.github, ghRepo: 'b');
      expect(DataService.cacheKey(a, 'latest'), isNot(DataService.cacheKey(b, 'latest')));
    });

    test('抓到壞 JSON 時退回好快取、不覆寫', () async {
      SharedPreferences.setMockInitialValues({});
      final s = AppSettings(source: DataSource.github);
      final goodBody = '{"schema_version":1,"markets":{"us":{"indices":[{}]},"tw":{"indices":[{}]}}}';
      final first = await DataService.load(s, 'latest', fetchOverride: () async => goodBody);
      expect(first.fromCache, isFalse);
      final second = await DataService.load(s, 'latest', fetchOverride: () async => '{"schema_version":1}');
      expect(second.fromCache, isTrue);
      expect(second.body, goodBody);
    });

    test('Token 讀取失敗時 fetchRemote 拋出 Token 例外、不退成匿名請求', () async {
      final s = AppSettings(source: DataSource.github, ghTokenLoadFailed: true);
      await expectLater(
        DataService.fetchRemote(s, 'latest'),
        throwsA(predicate((e) => '$e'.contains('Token'))),
      );
    });

    test('曾設定 Token 但讀不到時 ghTokenLoadFailed=true', () async {
      // 測試環境安全儲存 plugin 不可用會拋例外（程式碼已 catch），且無 legacy Token 可遷移
      SharedPreferences.setMockInitialValues({'ghTokenConfigured': true});
      final s = await AppSettings.load();
      expect(s.ghToken, isEmpty);
      expect(s.ghTokenLoadFailed, isTrue);
    });

    test('未設定過 Token 時 ghTokenLoadFailed=false（公開 repo 可匿名）', () async {
      SharedPreferences.setMockInitialValues({});
      final s = await AppSettings.load();
      expect(s.ghToken, isEmpty);
      expect(s.ghTokenLoadFailed, isFalse);
    });

    test('legacy Token 遷移時補寫 ghTokenConfigured 且不算讀取失敗', () async {
      SharedPreferences.setMockInitialValues({'ghToken': 'legacy-token'});
      final s = await AppSettings.load();
      expect(s.ghToken, 'legacy-token');
      expect(s.ghTokenLoadFailed, isFalse);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getBool('ghTokenConfigured'), isTrue);
    });

    test('timeAgo 日期型用日曆日、未來時間顯示時刻', () {
      final today = DateTime.now();
      final iso = '${today.year}-${today.month.toString().padLeft(2, '0')}-${today.day.toString().padLeft(2, '0')}';
      expect(timeAgo(iso), '今天');
      final future = DateTime.now().toUtc().add(const Duration(hours: 2)).toIso8601String();
      expect(timeAgo(future), isNot('剛剛'));
    });
  });
}
