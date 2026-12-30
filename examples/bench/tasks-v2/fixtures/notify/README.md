# notify

`notify.core.send(user, text)` takes a plain string today. Change the API: `send(user, message)`
takes a `notify.core.Message(subject, body)` and must raise TypeError when given anything else
(a plain string included). Update every caller in the package to build a Message; the subject each
caller should use is in its docstring.
