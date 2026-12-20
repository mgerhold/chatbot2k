"""Twitch events of the connected broadcaster channel (#338): follows, subs, gift subs, cheers, raids, hype trains and
stream online/offline.

`MonitoredStreamsManager` (`chatbot2k.live_notifications`) subscribes to them with EventSub, `parse_notification` turns
each notification into one of the models in `models`, and `TwitchEventDispatcher` (`AppState.twitch_events`) passes it
on to whoever subscribed (e.g. the event log and the event scripts), without them touching EventSub.
"""
