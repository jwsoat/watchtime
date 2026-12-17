# Manifest components are framework entry points. Keep their members so R8
# cannot strip lifecycle methods the system calls by name.
-keep class nz.jwsoat.watchtime.MainActivity { *; }
-keep class nz.jwsoat.watchtime.HeartbeatService { *; }
-keep class nz.jwsoat.watchtime.MediaListener { *; }
-keep class nz.jwsoat.watchtime.BootReceiver { *; }

# Heartbeat JSON is built by hand. Nothing in this app is deserialized by reflection.
