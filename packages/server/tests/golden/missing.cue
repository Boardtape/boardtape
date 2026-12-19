REM GENRE "DJ Set"
REM COMMENT "boardtape"
REM SOURCE "youtube"
REM SOURCE_ID "SyntheticC3"
REM TRACKLIST_URL "https://www.1001tracklists.com/tracklist/synthetic/syntheticc3.html"
PERFORMER "DJ Gaps"
TITLE "Synthetic Gappy Set"
FILE "Synthetic_Set [SyntheticC3].m4a" WAVE
  TRACK 01 AUDIO
    PERFORMER "Gap Artist 01"
    TITLE "Starts Late"
    REM ORIGINAL_START 0:00:30
    INDEX 01 00:00:00
    REM SKIPPED "Gap Artist 02 - Unknown Time" (no timestamp)
    REM SKIPPED "Gap Artist 03 - Null Time" (no timestamp)
    REM SKIPPED "Gap Artist 04 - Empty Time" (no timestamp)
  TRACK 02 AUDIO
    PERFORMER "Gap Artist 05"
    TITLE "Five Minutes"
    INDEX 01 05:00:00
    REM SKIPPED "Gap Artist 06 - Garbage Time" (unparseable timestamp 'soon-ish')
    REM SKIPPED "Gap Artist 07 - Goes Backwards" (non-monotonic 0:04:00 <= previous)
  TRACK 03 AUDIO
    PERFORMER "Gap Artist 08"
    TITLE "Twelve Minutes"
    INDEX 01 12:00:00
    REM SKIPPED "Gap Artist 09 - Exactly The End" (beyond end 0:30:00 >= 0:30:00)
    REM SKIPPED "Gap Artist 10 - Past The End" (beyond end 0:45:00 >= 0:30:00)
    REM SKIPPED "Gap Artist 11 - Way Past The End" (beyond end 1:20:00 >= 0:30:00)
