#property strict
#property version   "1.01"
#property description "Read-only GOLD M5 closed-bar publisher for the Gold Consensus dashboard. No trade functions."

input string InpSymbol = "GOLD";
input string InpEndpoint = "http://127.0.0.1:8080/api/mt5/ingest";
input string InpBearerToken = "";          // Set privately in EA inputs; never commit it.
input int    InpBarsToSend = 1200;            // Closed bars only; capped by the server at 1500.
input int    InpM1BarsToSend = 180;           // Optional closed M1 chart candles; 0 disables.
input int    InpPollSeconds = 30;
input int    InpTimeoutMs = 5000;

string JsonEscape(string value)
{
   StringReplace(value, "\\", "\\\\");
   StringReplace(value, "\"", "\\\"");
   StringReplace(value, "\r", "\\r");
   StringReplace(value, "\n", "\\n");
   return value;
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
