# aishiteru
tried to port EN translation of IxSheTell. the Switch port by Entergram has fewer lines than SFW PC version. to make matters worse, the line numbering doesn't skip anything, so you can't auto-patch the lines in. (if we compare `ayaka_01.ast` EN and switch JP versions, then we can see that JP line 14 is EN line 21)
>
i thought of auto-matching by vo. that worked, but it still left about half of the `ayaka_01.ast` untranslated. so i made "a questionnaire" that displays next 10 lines and makes you pick the correct one. then attached ollama and qwen3 to do it. btw, qwen3 can match them pretty consistently, but it's still too slow for my taste, so i've dropped it.

# 
you're free to use it as you see fit. maybe you'll figure it out, idk. i just wasted my own time, i guess.
