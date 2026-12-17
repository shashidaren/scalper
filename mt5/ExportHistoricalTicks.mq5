//+------------------------------------------------------------------+
//| ExportHistoricalTicks.mq5                                        |
//| Read-only export of broker Bid/Ask quote ticks to a CSV file.    |
//| No order, position, or account-history functions are used.       |
//+------------------------------------------------------------------+
#property strict
#property script_show_inputs
#property version   "1.01"
#property description "Read-only historical Bid/Ask tick exporter with raw and offset-adjusted timestamps"

input string   InpSymbol       = "GOLD"; // exact broker symbol (check suffix)
input datetime InpFromUTC      = D'2026.08.01 00:00:00';
input datetime InpToUTC        = D'2026.12.17 23:59:59';
input string   InpOutputFile   = "xm_gold_ticks.csv"; // saved in Common\\Files
input long     InpMaxTicks     = 2000000; // safety cap; inspect log if reached

#define CHUNK_MILLISECONDS 3600000

bool IsSafeFilename(const string name)
  {
   if(StringLen(name) < 5 || StringFind(name, "..") >= 0 ||
      StringFind(name, "\\") >= 0 || StringFind(name, "/") >= 0 ||
      StringFind(name, ":") >= 0)
      return false;
   string lower = name;
   StringToLower(lower);
   if(StringSubstr(lower, StringLen(lower)-4) != ".csv")
      return false;
   return true;
  }

void OnStart()
  {
   string symbol = InpSymbol;
   StringTrimLeft(symbol);
   StringTrimRight(symbol);
   if(symbol == "")
      symbol = _Symbol;

   if(!IsSafeFilename(InpOutputFile))
     {
      Print("Export stopped: output must be a simple .csv filename (no folder path).");
      return;
     }
   if(InpMaxTicks <= 0)
     {
      Print("Export stopped: InpMaxTicks must be positive.");
      return;
     }

   long from_msc = (long)InpFromUTC * 1000;
   long to_msc   = (long)InpToUTC * 1000 + 999;
   if(from_msc <= 0 || to_msc < from_msc)
     {
      Print("Export stopped: invalid UTC date range.");
      return;
     }

   if(!SymbolSelect(symbol, true))
     {
      PrintFormat("Export stopped: symbol '%s' is not available on this terminal (error %d).",
                  symbol, GetLastError());
      return;
     }
   long digits_value = 2;
   if(!SymbolInfoInteger(symbol, SYMBOL_DIGITS, digits_value))
     {
      PrintFormat("Export stopped: cannot read digits for '%s' (error %d).",
                  symbol, GetLastError());
      return;
     }
   int digits = (int)digits_value;

   // Preserve the timestamp exactly as returned in MqlTick.time_msc and also
   // provide a separate offset-adjusted candidate for comparison. The recent
   // exports show a timestamp convention mismatch, but do not establish which
   // representation is UTC. Never treat the adjusted candidate as verified
   // UTC, especially across historical broker DST transitions.
   long offset_seconds = (long)(TimeTradeServer() - TimeGMT());
   int offset_minutes = (int)MathRound((double)offset_seconds / 60.0);
   offset_seconds = (long)offset_minutes * 60;
   long offset_milliseconds = offset_seconds * 1000;

   ResetLastError();
   int file = FileOpen(InpOutputFile,
                       FILE_WRITE | FILE_CSV | FILE_ANSI | FILE_COMMON,
                       ',');
   if(file == INVALID_HANDLE)
     {
      PrintFormat("Export stopped: cannot create CSV (error %d).", GetLastError());
      return;
     }

   FileWrite(file, "time_msc_raw", "time_raw",
             "time_msc_minus_server_offset", "time_minus_server_offset",
             "server_offset_minutes_at_export", "bid", "ask", "last", "volume", "flags");
   long cursor = from_msc;
   long total_ticks = 0;
   long written = 0;
   datetime first_raw_time = 0, last_raw_time = 0;
   bool failed = false;
   bool capped = false;

   while(cursor <= to_msc)
     {
      long chunk_end = cursor + CHUNK_MILLISECONDS - 1;
      if(chunk_end < cursor || chunk_end > to_msc)
         chunk_end = to_msc;

      MqlTick ticks[];
      ResetLastError();
      int copied = CopyTicksRange(symbol, ticks, COPY_TICKS_INFO,
                                  (ulong)cursor, (ulong)chunk_end);
      if(copied < 0)
        {
         PrintFormat("CopyTicksRange failed for %s at UTC ms %I64d (error %d). "
                     "The CSV may be partial; do not use it as complete history.",
                     symbol, cursor, GetLastError());
         failed = true;
         break;
        }

      total_ticks += copied;
      for(int i = 0; i < copied; i++)
        {
         if(ticks[i].bid <= 0.0 || ticks[i].ask <= 0.0 ||
            ticks[i].ask < ticks[i].bid)
            continue;

         long raw_time_msc = (long)ticks[i].time_msc;
         long adjusted_time_msc = raw_time_msc - offset_milliseconds;
         datetime raw_time = (datetime)(raw_time_msc / 1000);
         datetime adjusted_time = (datetime)(adjusted_time_msc / 1000);
         if(written == 0)
            first_raw_time = raw_time;
         last_raw_time = raw_time;

         FileWrite(file,
                   (string)raw_time_msc,
                   TimeToString(raw_time, TIME_DATE | TIME_SECONDS),
                   (string)adjusted_time_msc,
                   TimeToString(adjusted_time, TIME_DATE | TIME_SECONDS),
                   offset_minutes,
                   DoubleToString(ticks[i].bid, digits),
                   DoubleToString(ticks[i].ask, digits),
                   DoubleToString(ticks[i].last, digits),
                   DoubleToString(ticks[i].volume_real, 8),
                   (string)ticks[i].flags);
         written++;
         if(written >= InpMaxTicks)
           {
            capped = true;
            break;
           }
        }
      if(capped)
         break;

      if(chunk_end == to_msc)
         break;
      cursor = chunk_end + 1; // adjacent chunks do not overlap
     }

   FileFlush(file);
   FileClose(file);

   string full_path = TerminalInfoString(TERMINAL_COMMONDATA_PATH) +
                      "\\Files\\" + InpOutputFile;
   PrintFormat("Tick export %s. Symbol=%s, requested range=%s through %s (inputs UTC), "
               "server offset at export=%d min, returned=%I64d, valid Bid/Ask rows=%I64d, "
               "first raw time=%s, last raw time=%s, file=%s",
               failed ? "INCOMPLETE" : (capped ? "STOPPED AT SAFETY CAP" : "finished"),
               symbol,
               TimeToString(InpFromUTC, TIME_DATE | TIME_SECONDS),
               TimeToString(InpToUTC, TIME_DATE | TIME_SECONDS),
               offset_minutes, total_ticks, written,
               TimeToString(first_raw_time, TIME_DATE | TIME_SECONDS),
               TimeToString(last_raw_time, TIME_DATE | TIME_SECONDS), full_path);
   if(capped)
      Print("Safety cap reached. This file is incomplete; raise InpMaxTicks and export again.");
   if(written == 0)
      Print("No valid Bid/Ask rows were exported. Confirm the symbol, dates, and broker history availability.");
   if(!failed && !capped)
      Print("Export completed. Verify date coverage and gaps before research; broker history may be incomplete.");
  }
//+------------------------------------------------------------------+
