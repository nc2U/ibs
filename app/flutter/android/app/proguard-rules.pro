# Flutter & Engine
-keep class io.flutter.app.** { *; }
-keep class io.flutter.plugin.** { *; }
-keep class io.flutter.util.** { *; }
-keep class io.flutter.view.** { *; }
-keep class io.flutter.** { *; }
-keep class io.flutter.plugins.** { *; }

# Play Core optional dependencies
-dontwarn com.google.android.play.core.**

# Firebase & Google Play Services
-keep class com.google.firebase.** { *; }
-keep class com.google.android.gms.** { *; }

# flutter_local_notifications (Gson / reflection)
-keep class com.dexterous.flutterlocalnotifications.** { *; }

# Keep generic signatures and annotations for JSON / reflection
-keepattributes *Annotation*,Signature,InnerClasses,EnclosingMethod
