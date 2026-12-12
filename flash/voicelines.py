"""Lines to read aloud while Flash learns a voice (voiceprint).

A big, mixed pool, so a long session never runs dry and every sound of the
language comes up: things said to Flash every day, questions, numbers and
names, short and long, calm and lively. The training screen shuffles them
and keeps going until the reader stops.
"""

LINES = (
    # Everyday asks
    "Hey Flash, turn on the kitchen lights and set them to warm white.",
    "What's on my calendar tomorrow morning, and do I need an umbrella?",
    "Remind me to call the dentist on Thursday at half past four.",
    "Play something quiet in the living room while I cook dinner.",
    "Lock the front door, close the garage, and turn the heat down.",
    "Read me my new messages, then tell me how long the drive will take.",
    "Set a timer for twelve minutes and let me know when the pizza's ready.",
    "Good morning. What's the weather like, and is anything due today?",
    "Dim the bedroom lamp to twenty percent and start the fan.",
    "Who sent me an email about the project this afternoon?",
    "Add oat milk, lemons and a bag of coffee beans to the shopping list.",
    "Wake me up at six fifteen, and play the news after the alarm.",
    "How far is the airport from here if I leave right now?",
    "Turn the thermostat up two degrees, it's freezing in here.",
    "Send a message to Sam saying I'm running about ten minutes late.",
    "What did I ask you to remember about the car insurance?",
    "Pause the music and turn the volume down in the office.",
    "Is the back door locked, and did anyone ring the bell today?",
    "Open my notes from yesterday's meeting and read the first part.",
    "Start the robot vacuum in the hallway, but skip the bedroom.",
    "Movie time. Close the blinds and dim everything to ten percent.",
    "Goodnight, Flash. Turn everything off and arm the alarm.",
    "Put a meeting with Jordan on Friday at two, for half an hour.",
    "Tell me a joke, but make it a short one this time.",
    "What's the score of the game, and who's winning?",
    "How many steps did I walk this week compared to last week?",
    "Find the photos from the beach trip and make a little album.",
    "Translate 'where is the train station' into Spanish for me.",
    "Spell 'necessary' for me, slowly, one letter at a time.",
    "What's thirty-seven times forty-eight, roughly?",
    "Cancel my three o'clock and let them know I'm sorry.",
    "Is it going to snow this weekend up in the mountains?",
    "Order the usual from the Thai place around seven.",
    "Turn off the porch light at midnight every night from now on.",
    "Which of my packages is arriving today, and roughly when?",
    "Remind me to water the plants when I get home.",
    "Read that last paragraph again, a little slower please.",
    "Make the living room lights a deep blue, like the ocean.",
    "How do I get a red wine stain out of a white shirt?",
    "Call Mom on speaker when you get a chance.",
    # Questions and talk
    "Honestly, what do you think of the idea I had this morning?",
    "Why does the sky look orange just before the sun goes down?",
    "Can you explain how a vaccine teaches the body to fight back?",
    "I'm thinking about learning the piano. Where should I start?",
    "Which is bigger, a blue whale or the longest dinosaur?",
    "Wait, did I already pay the electric bill this month?",
    "Okay, never mind that. Let's go back to the first plan.",
    "Yes, that's right. No, not that one, the other one.",
    "Hmm, give me a minute to think about it, then ask me again.",
    "Could you summarize the article I sent you in three sentences?",
    "What should I make for dinner with chicken, rice and spinach?",
    "Help me write a quick thank you note for the birthday gift.",
    "What time is it in Tokyo, and is it too late to call?",
    "Is there anything I forgot to do before the trip?",
    "Show me the cheapest flight to Chicago next Tuesday.",
    "Quick question: how long do boiled eggs keep in the fridge?",
    "Wow, that actually worked. Thanks, you're the best.",
    "Ugh, the printer is jammed again. Can you check it?",
    "Let's play a game of chess. I'll be white this time.",
    "What's a good word that means really, really happy?",
    # Numbers, names and places
    "My flight leaves at nine forty-five from gate twenty-three.",
    "The code is four, seven, nine, two, then the pound key.",
    "Zoe, Quentin and Xavier are coming over at eight.",
    "We drove from Phoenix to Albuquerque, then on to Denver.",
    "Thirty-three thousand three hundred and thirty-three.",
    "The address is one hundred and twelve Maple Avenue, apartment six.",
    "October, November, December, then it's a brand new year.",
    "Seven point five ounces of flour and a quarter cup of sugar.",
    "Fourteen, fifteen, sixteen, seventeen, eighteen, nineteen, twenty.",
    "Monday, Wednesday and Friday at a quarter to nine.",
    # Sounds of the language
    "The quick brown fox jumps over the lazy sleeping dog.",
    "She sells sea shells by the shore on sunny summer days.",
    "A big black bug bit a big black bear on the back.",
    "Thin threads of thick thistle thrive through the thaw.",
    "Unique New York, unique New York, you know you need unique New York.",
    "Red lorry, yellow lorry, rolling round the rainy road.",
    "Fresh fried fish, fish fresh fried, fried fish fresh.",
    "Which witch wished which wicked wish on Wednesday?",
    "The judge urged the jury to measure the usual pleasure.",
    "Through the rough cough, though thoughtful, he fought on.",
    "Cheerful children chased chickens across the church yard.",
    "Vivid violet vines wove over the vast old village wall.",
    "Zebras zigzag past the zoo's busy, buzzing gift shop.",
    "Wally the whale wondered where the waves were going.",
    "Gentle giraffes gather near the jagged orange hedge.",
    "The thunder rumbled under the thick, dark summer clouds.",
    "Peter's pepper plants produced plenty of purple peppers.",
    "Kind kittens can't keep quiet when the cupboard creaks.",
    "Shiny ships sail slowly past the shimmering shore.",
    "Hollow owls hoot over the howling, hilly heath.",
    # Longer, calmer reading
    ("The morning light came through the window and filled the room with a "
     "soft, golden glow."),
    ("After a long day at work, nothing beats a hot shower and a quiet "
     "evening at home."),
    ("The old bridge creaked in the wind, but it had stood for more than a "
     "hundred years."),
    ("If you mix yellow and blue paint together, you'll end up with a bright"
     " shade of green."),
    ("We packed sandwiches, apples and a thermos of tea, and walked up the "
     "hill to watch the sunrise."),
    ("The library smelled of old paper and polish, and every chair by the "
     "window was taken."),
    ("When the power went out, we lit candles and told stories until "
     "everyone fell asleep."),
    ("The recipe said to stir gently, but I was in a hurry and the sauce "
     "went everywhere."),
    ("Our neighbor's dog barks at every delivery truck, as if it's the first"
     " one he's ever seen."),
    ("By the time the train pulled into the station, the rain had finally "
     "stopped."),
    ("Learning something new is hard at first, and then one day it suddenly "
     "feels easy."),
    ("The garden needs weeding, the gutters need cleaning, and the fence "
     "needs a new coat of paint."),
    # Lively
    "Yes! We did it! I can't believe that actually worked on the first try!",
    "No way, are you serious? That's the best news I've heard all week.",
    "Hurry up, we're going to miss the start of the movie!",
    "Shh, keep it down, the baby is finally asleep.",
    "Oh no, I left my keys on the kitchen counter again.",
    "Happy birthday! Make a wish and blow out the candles.",
    "Ready, set, go! First one to the corner wins.",
    "Well, that was a surprise. I really didn't see that coming.",
)
