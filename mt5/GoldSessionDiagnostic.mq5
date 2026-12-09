#property strict
#property version "1.00"
#property description "Read-only GOLD broker trading and quote session diagnostic."

string TimeOfDay(const datetime value)
{
   long seconds = (long)value;
   if(seconds == 86400) return "24:00:00";
   if(seconds < 0 || seconds > 86400) return "INVALID";
   return StringFormat("%02d:%02d:%02d", (int)(seconds / 3600),
                       (int)((seconds % 3600) / 60), (int)(seconds % 60));
}

void OnStart()
{
   int f = FileOpen("GoldSessionDiagnostic.txt", FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(f == INVALID_HANDLE)
   {
      PrintFormat("Session diagnostic: cannot create output (error %d).", GetLastError());
      return;
   }
   string names[] = {"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"};
   datetime now = TimeTradeServer(), utc = TimeGMT();
   FileWriteString(f, "GOLD broker sessions (server time; no account or credentials)\r\n");
   FileWriteString(f, StringFormat("Approximate server UTC offset: %d minutes\r\n",
                   (int)MathRound((double)(now - utc) / 60.0)));
   for(int d = 0; d < 7; ++d)
   {
      for(int kind = 0; kind < 2; ++kind)
      {
         int found = 0;
         string output = names[d] + (kind == 0 ? " trade:" : " quote:");
         for(uint i = 0; i < 20; ++i)
         {
            datetime from, to;
            ResetLastError();
            bool ok = kind == 0 ? SymbolInfoSessionTrade("GOLD", (ENUM_DAY_OF_WEEK)d, i, from, to) :
                                  SymbolInfoSessionQuote("GOLD", (ENUM_DAY_OF_WEEK)d, i, from, to);
            if(!ok) break;
            output += " " + TimeOfDay(from) + "-" + TimeOfDay(to);
            ++found;
         }
         if(found == 0) output += " none reported";
         if(found == 20) output += " (truncated)";
         FileWriteString(f, output + "\r\n");
      }
   }
   FileWriteString(f, "Reported weekly sessions may not include holidays or exceptional outages.\r\n");
   FileClose(f);
   Print("Session diagnostic finished; see MQL5/Files/GoldSessionDiagnostic.txt.");
}
