"""One-time setup helper: generates a fresh Fernet key for the email
transport's encrypted-attachment path. Run once per peer relationship,
hand the printed key to the OTHER side out-of-band (never over email --
you can't bootstrap an encrypted channel by sending the key over the
channel it unlocks). Each side stores the SAME key at whatever path
its own peers.json/node_config.json points fernet_key_path at.
"""
from cryptography.fernet import Fernet

if __name__ == "__main__":
    print(Fernet.generate_key().decode("ascii"))
