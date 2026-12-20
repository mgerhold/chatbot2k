# Bundled term lists

The `*.txt` files are taken unchanged from the
[List of Dirty, Naughty, Obscene, and Otherwise Bad Words](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words)
(commit `5faf2ba42d7b1c0977169ec3611df25a3c08eb13`), by Shutterstock and its contributors, licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

The admin area imports them on request (Text Moderation → Import lists). The import leaves out some terms that collide
with everyday English or German words, and adds common words that must never count as a similar spelling of a term:
see `chatbot2k.moderation.term_lists`.
