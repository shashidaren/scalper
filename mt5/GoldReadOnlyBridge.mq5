#property strict
#property version   "1.02"
#property description "Read-only GOLD M5 closed-bar publisher for the Gold Consensus dashboard. No order execution."

input string InpSymbol = "GOLD";
input string InpEndpoint = "http://127.0.0.1:8080/api/mt5/ingest";
input string InpBearerToken = "";          // Set privately in EA inputs; never commit it.
input int    InpBarsToSend = 4000;            // Closed bars only; capped by the server at 5000. H4 needs about 4000.
input bool   InpShareRiskSnapshot = false;  // Explicit opt-in: account amounts and broker sizing specs.
input int    InpM1BarsToSend = 180;           // Optional closed M1 chart candles; 0 disables.
input int    InpPollSeconds = 10;
input int    InpTimeoutMs = 5000;

string JsonEscape(string value)
{
   string out = "";
   int n = StringLen(value);
   for(int i = 0; i < n; i++)
   {
      ushort ch = StringGetCharacter(value, i);
      if(ch == '\\')      out += "\\\\";
      else if(ch == '"')  out += "\\\"";
      else if(ch == 0x08) out += "\\b";
      else if(ch == 0x0C) out += "\\f";
      else if(ch == 0x0A) out += "\\n";
      else if(ch == 0x0D) out += "\\r";
      else if(ch == 0x09) out += "\\t";
      else if(ch < 0x20)  out += StringFormat("\\u%04x", (int)ch);
      else                out += ShortToString(ch);
   }
   return out;
}

bool IsLoopbackHttpEndpoint(string endpoint)
{
   string lower = endpoint;
   StringToLower(lower);
   return StringFind(lower, "http://127.0.0.1") == 0
       || StringFind(lower, "http://localhost") == 0
       || StringFind(lower, "http://[::1]") == 0;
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
   if(InpTimeoutMs < 1000 || InpTimeoutMs > 30000)
   {
      Print("GoldReadOnlyBridge: timeout must be between 1000 and 30000 ms.");
      return INIT_PARAMETERS_INCORRECT;
   }
   if(InpBarsToSend < 100 || InpBarsToSend > 5000)
   {
      Print("GoldReadOnlyBridge: InpBarsToSend must be between 100 and 5000 bars.");
      return INIT_PARAMETERS_INCORRECT;
   }
   string lower_endpoint = InpEndpoint;
   StringToLower(lower_endpoint);
   if(StringFind(lower_endpoint, "http://") == 0 && !IsLoopbackHttpEndpoint(InpEndpoint))
   {
      Print("GoldReadOnlyBridge: WARNING - sending bearer token over non-loopback plain HTTP. Use HTTPS or a private VPN tunnel.");
   }
   // DST caveat: OnTimer computes a single UTC offset from TimeCurrent()-TimeGMT(),
   // so older bars spanning a broker DST switch may shift by 1 hour.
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
   int count = MathMax(60, MathMin(InpBarsToSend, 5000));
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
   string resp_text = CharArrayToString(response_data, 0, WHOLE_ARRAY, CP_UTF8);
   if(status != 200)
   {
      string detail = StringSubstr(resp_text, 0, 200);
      Print("GoldReadOnlyBridge: dashboard returned HTTP ", status,
            (StringLen(detail) > 0 ? " (" + detail + ")" : ""),
            ". Check the bridge token, expected symbol, and server logs.");
      return;
   }
   if(StringFind(resp_text, "\"error\"") >= 0 || StringFind(resp_text, "\"ok\":false") >= 0 ||
      StringFind(resp_text, "\"ok\": false") >= 0)
   {
      Print("GoldReadOnlyBridge: dashboard rejected payload in HTTP 200 body: ",
            StringSubstr(resp_text, 0, 200));
      return;
   }
   Print("GoldReadOnlyBridge: published ", copied, " closed ", InpSymbol, " M5 bars; UTC offset ",
         offset_minutes, " min; point ", DoubleToString(point_size, digits), ".");
}
