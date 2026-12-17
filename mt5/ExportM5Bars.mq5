//+------------------------------------------------------------------+
//| ExportM5Bars.mq5                                                 |
//| Read-only diagnostic export of closed broker M5 bars.            |
//| No order, position, or account-history functions are used.        |
//+------------------------------------------------------------------+
#property strict
#property script_show_inputs
#property version   "1.00"
#property description "Read-only export of recent closed GOLD M5 bars and UTC mapping"

input string InpSymbol = "GOLD";                 // Exact broker symbol (check suffix)
input int    InpBarsToExport = 200;              // Most recent closed M5 bars; max 5000
input string InpOutputFile = "gold_m5_diag.csv"; // Saved in Common\\Files

bool IsSafeFilename(const string name)
  {
   int n = StringLen(name);
   if(n < 5 || StringFind(name, "..") >= 0 ||
      StringFind(name, "\\") >= 0 || StringFind(name, "/") >= 0 ||
      StringFind(name, ":") >= 0)
      return false;
   string lower = name;
   StringToLower(lower);
   return StringSubstr(lower, n - 4) == ".csv";
  }

void OnStart()
  {
   string symbol = InpSymbol;
   StringTrimLeft(symbol);
   StringTrimRight(symbol);
   if(symbol == "")
      symbol = _Symbol;

   if(InpBarsToExport < 20 || InpBarsToExport > 5000)
     {
      Print("M5 export stopped: InpBarsToExport must be between 20 and 5000.");
      return;
     }
   if(!IsSafeFilename(InpOutputFile))
     {
      Print("M5 export stopped: output must be a simple .csv filename (no folder path).");
      return;
     }
   if(!SymbolSelect(symbol, true))
     {
      PrintFormat("M5 export stopped: symbol '%s' is unavailable (error %d).",
                  symbol, GetLastError());
      return;
     }

   long offset_seconds = (long)(TimeTradeServer() - TimeGMT());
   int offset_minutes = (int)MathRound((double)offset_seconds / 60.0);
   offset_seconds = (long)offset_minutes * 60;
   double point_size = SymbolInfoDouble(symbol, SYMBOL_POINT);
   int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);
   if(point_size <= 0.0 || digits < 0 || digits > 10)
     {
      PrintFormat("M5 export stopped: invalid point size/digits for '%s'.", symbol);
      return;
     }

   MqlRates rates[];
   ArraySetAsSeries(rates, false);
   ResetLastError();
   // Shift 1 starts from the last completed candle; shift 0 is omitted.
   int copied = CopyRates(symbol, PERIOD_M5, 1, InpBarsToExport, rates);
   if(copied < 1)
     {
      PrintFormat("M5 export stopped: CopyRates returned %d (error %d).",
                  copied, GetLastError());
      return;
     }

   int file = FileOpen(InpOutputFile,
                       FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON,
                       ',');
   if(file == INVALID_HANDLE)
     {
      PrintFormat("M5 export stopped: cannot create CSV (error %d).", GetLastError());
      return;
     }

   FileWrite(file, "bar_server_epoch", "bar_server_time",
             "bar_utc_epoch", "bar_utc_time", "utc_offset_minutes",
             "point_size", "open", "high", "low", "close",
             "tick_volume", "spread_points");

   int written = 0;
   datetime first_server = 0, first_utc = 0, last_server = 0, last_utc = 0;
   for(int i = 0; i < copied; i++)
     {
      if(rates[i].time <= 0)
         continue;
      datetime server_time = rates[i].time;
      datetime utc_time = (datetime)((long)server_time - offset_seconds);
      if(i > 0 && rates[i].time <= rates[i - 1].time)
        {
         FileClose(file);
         Print("M5 export stopped: CopyRates timestamps are not strictly increasing.");
         return;
        }
      if(rates[i].high < MathMax(rates[i].open, MathMax(rates[i].close, rates[i].low)) ||
         rates[i].low > MathMin(rates[i].open, MathMin(rates[i].close, rates[i].high)))
        {
         FileClose(file);
         PrintFormat("M5 export stopped: inconsistent OHLC at %s.",
                     TimeToString(server_time, TIME_DATE | TIME_SECONDS));
         return;
        }

      FileWrite(file,
                (string)((long)server_time),
                TimeToString(server_time, TIME_DATE | TIME_SECONDS),
                (string)((long)utc_time),
                TimeToString(utc_time, TIME_DATE | TIME_SECONDS),
                offset_minutes,
                DoubleToString(point_size, 8),
                DoubleToString(rates[i].open, digits),
                DoubleToString(rates[i].high, digits),
                DoubleToString(rates[i].low, digits),
                DoubleToString(rates[i].close, digits),
                (string)rates[i].tick_volume,
                (string)rates[i].spread);
      if(written == 0)
        {
         first_server = server_time;
         first_utc = utc_time;
        }
      last_server = server_time;
      last_utc = utc_time;
      written++;
     }

   FileFlush(file);
   FileClose(file);

   string full_path = TerminalInfoString(TERMINAL_COMMONDATA_PATH) +
                      "\\Files\\" + InpOutputFile;
   PrintFormat("M5 bar export finished. Symbol=%s, timeframe=M5, bars=%d, "
               "UTC offset=%d min, first server=%s / UTC=%s, "
               "last server=%s / UTC=%s, file=%s",
               symbol, written, offset_minutes,
               TimeToString(first_server, TIME_DATE | TIME_SECONDS),
               TimeToString(first_utc, TIME_DATE | TIME_SECONDS),
               TimeToString(last_server, TIME_DATE | TIME_SECONDS),
               TimeToString(last_utc, TIME_DATE | TIME_SECONDS), full_path);
  }
//+------------------------------------------------------------------+
