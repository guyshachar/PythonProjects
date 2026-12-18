# Keep the app's @Serializable models (JSON from the API) and their generated serializers.
-keep,includedescriptorclasses class com.refereex.cheerapp.**$$serializer { *; }
-keepclassmembers class com.refereex.cheerapp.** {
    *** Companion;
    kotlinx.serialization.KSerializer serializer(...);
}
-keepattributes *Annotation*, InnerClasses, Signature, EnclosingMethod
# OkHttp optional platform classes.
-dontwarn org.conscrypt.**
-dontwarn org.bouncycastle.**
-dontwarn org.openjsse.**
