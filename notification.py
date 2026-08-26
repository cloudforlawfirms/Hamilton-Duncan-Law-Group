"""Send email via Gmail SMTP using env APP_PASSWORD and recipients."""
import smtplib
from email.message import EmailMessage
import ssl
import os
from dotenv import load_dotenv

load_dotenv()

password = os.getenv("APP_PASSWORD")

sender = os.getenv("EMAIL_SENDER")
recipients_raw = os.getenv("EMAIL_RECIPIENTS")
recipients = recipients_raw.split(",") if recipients_raw else []

def send_email(subject, body):
    """Send plain-text email to EMAIL_RECIPIENTS."""
    msg = EmailMessage()

    # Use the arguments passed to the function
    msg.set_content(body)
    msg['Subject'] = subject
    msg['From'] = sender

    # Join the Python list into a single comma-separated string
    msg['To'] = ", ".join(recipients)

    # Send
    context = ssl.create_default_context()
    try:
        with smtplib.SMTP('smtp.gmail.com', 587) as server:
            server.starttls(context=context)
            server.login(sender, password)
            server.send_message(msg)
            print(f"Success: Email sent to {len(recipients)} recipients.")
    except Exception as e:
        print(f"Error sending email: {e}")


if __name__ == "__main__":
    test_subject = "Automated Test Email"
    test_body = "This is a test email sent from my Python script!"
    send_email(test_subject, test_body)