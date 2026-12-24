# Python calls these by name.
-keep class dev.ratrun.Local$Alerts { public *; }
-keepclassmembers class dev.ratrun.** { @android.webkit.JavascriptInterface public *; }
