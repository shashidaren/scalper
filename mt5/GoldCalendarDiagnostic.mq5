#property strict
#property version "1.00"
#property description "One-shot read-only USD calendar diagnostic; no trading or network requests."

// Writes public calendar and symbol statistics only. It never reads account
// data, credentials, positions, EA inputs, or Telegram configuration.
void Line(const int file, const string value)
{
   FileWriteString(file, value + "\r\n");
}

void OnStart()
{
   ResetLastError();
   int f = FileOpen("GoldCalendarDiagnostic.txt", FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(f == INVALID_HANDLE)
   {
      PrintFormat("Calendar diagnostic: cannot create output file (error %d).", GetLastError());
      return;
   }
   datetime now = TimeTradeServer(), utc = TimeGMT();
   Line(f, "Gold calendar diagnostic (read-only, no Telegram, no orders)");
   Line(f, "Server time: " + TimeToString(now, TIME_DATE | TIME_MINUTES));
   Line(f, "UTC time: " + TimeToString(utc, TIME_DATE | TIME_MINUTES));
   Line(f, StringFormat("Approximate server UTC offset minutes: %d", (int)MathRound((double)(now - utc) / 60.0)));
   if(now <= 0 || utc <= 0)
   {
      Line(f, "FAIL: time unavailable.");
      FileClose(f);
      return;
   }
   MqlTick tick;
   double point = SymbolInfoDouble("GOLD", SYMBOL_POINT);
   if(SymbolInfoTick("GOLD", tick) && point > 0 && tick.bid > 0 && tick.ask >= tick.bid)
      Line(f, StringFormat("GOLD point size: %s; current spread: %.1f points; quote server time: %s",
           DoubleToString(point, 8), (tick.ask - tick.bid) / point, TimeToString(tick.time, TIME_DATE | TIME_MINUTES)));
   else
      Line(f, "GOLD point size or quote unavailable.");

   datetime start = now - 86400, end = now + 7 * 86400;
   MqlCalendarValue rows[];
   ResetLastError();
   int count = CalendarValueHistory(rows, start, end, NULL, "USD");
   int error = GetLastError();
   Line(f, StringFormat("USD calendar records: %d; query error code: %d", count, error));
   if(count <= 0 || count > 500)
   {
      Line(f, "FAIL: no calendar results, an error, or too many events for the proposed bridge.");
      FileClose(f);
      return;
   }
   int exact = 0, uncertain = 0, soon = 0, printed = 0;
   bool valid = true;
   for(int i = 0; i < count; ++i)
   {
      MqlCalendarEvent event;
      if(!CalendarEventById(rows[i].event_id, event))
      {
         valid = false;
         Line(f, StringFormat("FAIL: event details unavailable (error %d).", GetLastError()));
         break;
      }
      if(rows[i].time < start || rows[i].time > end || StringLen(event.name) == 0 || StringLen(event.name) > 200)
      {
         valid = false;
         Line(f, "FAIL: invalid event name or event outside requested window.");
         break;
      }
      bool timed = event.time_mode == CALENDAR_TIMEMODE_DATETIME;
      if(timed) ++exact; else ++uncertain;
      if(rows[i].time >= now - 20 * 60 && rows[i].time <= now + 30 * 60) ++soon;
      if(rows[i].time >= now - 20 * 60 && rows[i].time <= now + 48 * 3600 && printed < 30)
      {
         Line(f, StringFormat("USD event (server time): %s | %s | %s",
              TimeToString(rows[i].time, TIME_DATE | TIME_MINUTES),
              timed ? "exact" : "uncertain time", event.name));
         ++printed;
      }
   }
   Line(f, StringFormat("Exact-time events: %d; uncertain-time events: %d; events in blackout window: %d", exact, uncertain, soon));
   Line(f, valid ? "PASS: calendar query and event details returned; completeness and freshness are NOT proven." :
                   "FAIL: calendar result incomplete; proposed gate would stand down.");
   Line(f, "Note: any uncertain-time event near today may also cause stand down; verify the calendar independently.");
   FileClose(f);
   Print("Calendar diagnostic finished; output is in MQL5/Files/GoldCalendarDiagnostic.txt.");
}
