#property strict
#property version   "1.05"
#property description "Read-only GOLD M5 closed-bar publisher for the Gold Consensus dashboard. No order execution."

input string InpSymbol = "GOLD";
input string InpEndpoint = "http://127.0.0.1:8080/api/mt5/ingest";
input string InpBearerToken = "";          // Set privately in EA inputs; never commit it.
input int    InpBarsToSend = 1200;            // Closed bars only; capped by the server at 1500.
input bool   InpShareCalendar = false;      // Optional automatic USD calendar; failures withhold it.
input bool   InpShareSessions = false;      // Optional read-only broker GOLD week hours; closures only.
input bool   InpShareRiskSnapshot = false;  // Explicit opt-in: account amounts and broker sizing specs.
input int    InpM1BarsToSend = 180;           // Optional closed M1 chart candles; 0 disables.
input int    InpPollSeconds = 30;
input int    InpTimeoutMs = 5000;

string JsonEscape(string value)
{
   StringReplace(value, "\\", "\\\\");
   StringReplace(value, "\"", "\\\"");
   StringReplace(value, "\r", "\\r");
   StringReplace(value, "\n", "\\n");
   StringReplace(value, "\t", "\\t");
   return value;
}

// Cached briefly so calendar queries cannot block every M5 update. Calendar
// timestamps use trade-server time, like the candle timestamps.
string calendar_json = "";
datetime calendar_refreshed = 0;

void RefreshCalendar()
{
   datetime now = TimeTradeServer();
   if(now <= 0) { calendar_json = ""; return; }
   if(calendar_refreshed > 0 && now >= calendar_refreshed && now - calendar_refreshed < 120) return;
   calendar_refreshed = now;
   calendar_json = "";
   datetime start = now - 86400, end = now + 7 * 86400;
   MqlCalendarValue values[];
   ResetLastError();
   int count = CalendarValueHistory(values, start, end, NULL, "USD");
   if(count <= 0 || count > 2000) return;
   string events = "";
   int event_count = 0;
   for(int i = 0; i < count; ++i)
   {
      MqlCalendarEvent ev;
      if(!CalendarEventById(values[i].event_id, ev)) return;
      // Importance is shared so the dashboard can block high-importance items
      // plus the named major releases without trusting any single label.
      // Importance 0 (none) is sent as 0 and blocked conservatively.
      if(values[i].time < start || values[i].time > end || StringLen(ev.name) == 0 || StringLen(ev.name) > 200) return;
      int importance = (int)ev.importance;
      if(importance < 0 || importance > 4) importance = 0;
      if(event_count++ >= 500) return;
      if(StringLen(events) > 0) events += ",";
      events += StringFormat("{\"name\":\"%s\",\"time_server_epoch\":%I64d,\"exact\":%s,\"importance\":%d}",
         JsonEscape(ev.name), (long)values[i].time,
         ev.time_mode == CALENDAR_TIMEMODE_DATETIME ? "true" : "false", importance);
   }
   // An empty result cannot distinguish an empty calendar from an unloaded one.
   if(event_count == 0) return;
   calendar_json = StringFormat(",\"usd_calendar\":{\"fetched_server_epoch\":%I64d,\"start_server_epoch\":%I64d,\"end_server_epoch\":%I64d,\"events\":[%s]}",
                                 (long)now, (long)start, (long)end, events);
}

// Broker-published weekly quote sessions (server clock), read-only. Only the
// reported windows are sent; the dashboard still fails closed when absent.
string SessionsJson()
{
   string rows = "";
   int count = 0;
   for(int d = 0; d < 7; ++d)
   {
      for(uint i = 0; i < 10; ++i)
      {
         datetime from, to;
         ResetLastError();
         if(!SymbolInfoSessionQuote(InpSymbol, (ENUM_DAY_OF_WEEK)d, i, from, to))
            break;
         long start = (long)from, finish = (long)to;
         if(start < 0 || start >= 86400 || finish < 0 || finish > 86400 || start == finish)
            return "";
         if(count >= 40)
            return "";
         if(count++ > 0) rows += ",";
         rows += StringFormat("{\"day_of_week\":%d,\"from_seconds\":%I64d,\"to_seconds\":%I64d}",
                              d, start, finish);
      }
   }
   if(count == 0)
      return "";
   return StringFormat(",%s", "\"broker_sessions\":{\"sessions\":[" + rows + "]}");
}

int OnInit()
{
   if(StringLen(InpBearerToken) < 32)
   {
      Print("GoldReadOnlyBridge: set a long bearer token in the EA inputs; no request was sent.");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(!SymbolSelect(InpSymbol, true))
   {
      Print("GoldReadOnlyBridge: symbol is not available: ", InpSymbol);
      return INIT_FAILED;
   }
   if(InpPollSeconds < 10 || InpPollSeconds > 300)
   {
      Print("GoldReadOnlyBridge: poll interval must be between 10 and 300 seconds.");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(!EventSetTimer(InpPollSeconds))
   {
      Print("GoldReadOnlyBridge: could not start timer; error ", GetLastError());
      return INIT_FAILED;
   }
   PublishClosedBars();
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
}

void OnTimer()
{
   PublishClosedBars();
}

void PublishClosedBars()
{
   int count = MathMax(60, MathMin(InpBarsToSend, 1500));
   MqlRates rates[];
   ArraySetAsSeries(rates, false);

   // Start at shift 1: shift 0 is the candle still forming and is never sent.
   int copied = CopyRates(InpSymbol, PERIOD_M5, 1, count, rates);
   if(copied < 60)
   {
      Print("GoldReadOnlyBridge: waiting for at least 60 closed M5 bars; copied ", copied);
      return;
   }

   long offset_seconds = (long)(TimeTradeServer() - TimeGMT());
   int offset_minutes = (int)MathRound((double)offset_seconds / 60.0);
   double point_size = SymbolInfoDouble(InpSymbol, SYMBOL_POINT);
   int digits = (int)SymbolInfoInteger(InpSymbol, SYMBOL_DIGITS);
   MqlTick tick;
   if(!SymbolInfoTick(InpSymbol, tick) || tick.bid <= 0.0 || tick.ask < tick.bid)
   {
      Print("GoldReadOnlyBridge: no valid current bid/ask quote for ", InpSymbol);
      return;
   }
   if(point_size <= 0.0 || digits < 0 || digits > 10)
   {
      Print("GoldReadOnlyBridge: invalid symbol point/digits for ", InpSymbol);
      return;
   }

   string body = StringFormat(
      "{\"symbol\":\"%s\",\"timeframe\":\"M5\",\"point_size\":%s,\"utc_offset_minutes\":%d,\"quote_server_epoch\":%I64d,\"bid\":%s,\"ask\":%s,\"bars\":[",
      JsonEscape(InpSymbol), DoubleToString(point_size, 8), offset_minutes,
      (long)tick.time, DoubleToString(tick.bid, digits), DoubleToString(tick.ask, digits));

   // CopyRates stores the oldest copied bar first when the array is not series.
   for(int i = 0; i < copied; i++)
   {
      if(i > 0)
         body += ",";
      body += StringFormat(
         "{\"time_server_epoch\":%I64d,\"open\":%s,\"high\":%s,\"low\":%s,\"close\":%s,\"tick_volume\":%I64u,\"spread_points\":%d}",
         (long)rates[i].time,
         DoubleToString(rates[i].open, digits),
         DoubleToString(rates[i].high, digits),
         DoubleToString(rates[i].low, digits),
         DoubleToString(rates[i].close, digits),
         rates[i].tick_volume,
         rates[i].spread);
   }
   body += "]";
   // M1 is an optional chart-only stream. Missing M1 history must not stop
   // the existing M5 analysis, and shift 0 is never published.
   int m1_count = MathMax(0, MathMin(InpM1BarsToSend, 500));
   if(m1_count > 0)
   {
      MqlRates m1_rates[];
      ArraySetAsSeries(m1_rates, false);
      int m1_copied = CopyRates(InpSymbol, PERIOD_M1, 1, m1_count, m1_rates);
      if(m1_copied > 0)
      {
         body += ",\"m1_bars\":[";
         for(int i = 0; i < m1_copied; i++)
         {
            if(i > 0) body += ",";
            body += StringFormat(
               "{\"time_server_epoch\":%I64d,\"open\":%s,\"high\":%s,\"low\":%s,\"close\":%s,\"tick_volume\":%I64u,\"spread_points\":%d}",
               (long)m1_rates[i].time, DoubleToString(m1_rates[i].open, digits),
               DoubleToString(m1_rates[i].high, digits), DoubleToString(m1_rates[i].low, digits),
               DoubleToString(m1_rates[i].close, digits), m1_rates[i].tick_volume, m1_rates[i].spread);
         }
         body += "]";
      }
   }
   if(InpShareCalendar)
   {
      RefreshCalendar();
      body += calendar_json; // omission means unavailable, never an empty/clear calendar
   }
   if(InpShareSessions)
      body += SessionsJson(); // omission keeps the strict contiguous-history rules
   // Optional account and broker data. No account identifier, password,
   // token or trading operation is included. OrderCalcProfit is a read-only
   // broker calculation; a one-tick estimate is not a guaranteed stop loss.
   if(InpShareRiskSnapshot)
   {
      double balance = AccountInfoDouble(ACCOUNT_BALANCE);
      double equity = AccountInfoDouble(ACCOUNT_EQUITY);
      double credit = AccountInfoDouble(ACCOUNT_CREDIT);
      string currency = AccountInfoString(ACCOUNT_CURRENCY);
      double lot_min = SymbolInfoDouble(InpSymbol, SYMBOL_VOLUME_MIN);
      double lot_max = SymbolInfoDouble(InpSymbol, SYMBOL_VOLUME_MAX);
      double lot_step = SymbolInfoDouble(InpSymbol, SYMBOL_VOLUME_STEP);
      double tick_size = SymbolInfoDouble(InpSymbol, SYMBOL_TRADE_TICK_SIZE);
      double buy_profit = 0.0, sell_profit = 0.0;
      bool buy_ok = false, sell_ok = false;
      if(lot_min > 0 && tick_size > 0 && tick.ask > tick_size)
      {
         buy_ok = OrderCalcProfit(ORDER_TYPE_BUY, InpSymbol, lot_min,
                                  tick.ask, tick.ask - tick_size, buy_profit);
         sell_ok = OrderCalcProfit(ORDER_TYPE_SELL, InpSymbol, lot_min,
                                   tick.bid, tick.bid + tick_size, sell_profit);
      }
      if(buy_ok && sell_ok && buy_profit < 0 && sell_profit < 0 &&
         balance > 0 && equity > 0 && lot_max >= lot_min && lot_step > 0 &&
         StringLen(currency) > 0 && MathIsValidNumber(balance) && MathIsValidNumber(equity) &&
         MathIsValidNumber(credit) && MathIsValidNumber(lot_min) && MathIsValidNumber(lot_max) &&
         MathIsValidNumber(lot_step) && MathIsValidNumber(tick_size) &&
         MathIsValidNumber(buy_profit) && MathIsValidNumber(sell_profit))
      {
         body += StringFormat(
            ",\"account_risk\":{\"currency\":\"%s\",\"balance\":%s,\"equity\":%s,\"credit\":%s,\"volume_min\":%s,\"volume_max\":%s,\"volume_step\":%s,\"tick_size\":%s,\"buy_loss_per_tick_min_lot\":%s,\"sell_loss_per_tick_min_lot\":%s}",
            JsonEscape(currency), DoubleToString(balance, 8), DoubleToString(equity, 8), DoubleToString(credit, 8),
            DoubleToString(lot_min, 8), DoubleToString(lot_max, 8), DoubleToString(lot_step, 8),
            DoubleToString(tick_size, 8), DoubleToString(-buy_profit, 8), DoubleToString(-sell_profit, 8));
      }
   }
   body += "}";

   char request_data[];
   int byte_count = StringToCharArray(body, request_data, 0, WHOLE_ARRAY, CP_UTF8);
   if(byte_count <= 1)
   {
      Print("GoldReadOnlyBridge: could not encode request body.");
      return;
   }
   ArrayResize(request_data, byte_count - 1); // omit the terminating NUL

   string headers = "Content-Type: application/json\r\nAuthorization: Bearer "
                    + InpBearerToken + "\r\n";
   char response_data[];
   string response_headers;
   ResetLastError();
   int status = WebRequest("POST", InpEndpoint, headers, InpTimeoutMs,
                           request_data, response_data, response_headers);
   if(status == -1)
   {
      Print("GoldReadOnlyBridge: WebRequest failed, error ", GetLastError(),
            ". Check the MT5 WebRequest allowlist and local dashboard service.");
      return;
   }
   if(status != 200)
   {
      Print("GoldReadOnlyBridge: dashboard returned HTTP ", status,
            ". Check the bridge token, expected symbol, and server logs.");
      return;
   }
   Print("GoldReadOnlyBridge: published ", copied, " closed GOLD M5 bars; UTC offset ",
         offset_minutes, " min; point ", DoubleToString(point_size, digits), ".");
}
