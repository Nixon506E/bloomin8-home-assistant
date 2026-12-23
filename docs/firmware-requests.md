# BLOOMIN8 firmware requests

## Fixed on the 28.5-inch frame in 0.3.4

- **Playlist names with spaces.** Verified reading and deleting an existing three-photo playlist through the local API.
- **Start at a selected photo.** Send the photo path in the `image` field of `POST /show` with `play_type=2`.
- **Edited playlist order.** Playback continues from the displayed photo in the saved order.
- **Next photo change.** During a local slideshow, `GET /deviceInfo` reports the change time in `next_time`.

See the [BLOOMIN8 release notes](https://support.bloomin8.com/hc/en-us/articles/13924709138831-Download-Firmware) for the firmware changes.

## Feature requests

### Set quiet hours for local playlists

Let users set a daily blackout period in local time. Skip playlist wakes during that period to save battery and resume playback afterward.

### Make Wi-Fi optional on playlist wakes

Firmware 0.3.4 can advance a local slideshow while offline. Add a setting to skip the Wi-Fi connection attempt on each playlist wake to save battery.
