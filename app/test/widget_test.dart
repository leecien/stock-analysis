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
