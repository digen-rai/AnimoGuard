import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import os
import database

class EmailNotifier:
    @staticmethod
    def send_alert(event):
        try:
            enabled = database.get_setting('email_alerts_enabled', '0') == '1'
            if not enabled:
                return False

            host = database.get_setting('smtp_host', '')
            port_str = database.get_setting('smtp_port', '587')
            user = database.get_setting('smtp_user', '')
            password = database.get_setting('smtp_password', '')
            sender = database.get_setting('smtp_from', '')
            recipients_str = database.get_setting('alert_recipients', '')

            if not host or not port_str or not user or not password or not sender or not recipients_str:
                print("[EMAIL] Configuration incomplete. Skipping email alert.")
                return False

            recipients = [r.strip() for r in recipients_str.split(',') if r.strip()]
            if not recipients:
                return False

            port = int(port_str)

            # HTML email content
            subject = f"[AnimoGuard Alert] {event.get('event_type')} - {event.get('name')}"
            
            html = f"""
            <html>
            <body style="font-family: Arial, sans-serif; background-color: #1a1c23; color: #e2e8f0; padding: 20px;">
                <div style="max-width: 600px; margin: 0 auto; background-color: #242630; border: 1px solid #3b3d4a; border-radius: 8px; padding: 20px;">
                    <h2 style="color: #ff3366; border-bottom: 1px solid #3b3d4a; padding-bottom: 10px;">AnimoGuard Surveillance Alert</h2>
                    <table style="width: 100%; border-collapse: collapse; margin-top: 15px;">
                        <tr>
                            <td style="padding: 8px 0; font-weight: bold; color: #94a3b8; width: 150px;">Event Type:</td>
                            <td style="padding: 8px 0; color: #f8fafc;">{event.get('event_type')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px 0; font-weight: bold; color: #94a3b8;">Subject:</td>
                            <td style="padding: 8px 0; color: #f8fafc;">{event.get('name')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px 0; font-weight: bold; color: #94a3b8;">Timestamp:</td>
                            <td style="padding: 8px 0; color: #f8fafc;">{event.get('timestamp')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px 0; font-weight: bold; color: #94a3b8;">Camera ID:</td>
                            <td style="padding: 8px 0; color: #f8fafc;">{event.get('camera_id')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px 0; font-weight: bold; color: #94a3b8;">Emotion:</td>
                            <td style="padding: 8px 0; color: #f8fafc;">{event.get('dominant_emotion')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px 0; font-weight: bold; color: #94a3b8;">Stress Score:</td>
                            <td style="padding: 8px 0; color: #ff3366; font-weight: bold;">{event.get('stress_score')}%</td>
                        </tr>
                        <tr>
                            <td style="padding: 8px 0; font-weight: bold; color: #94a3b8;">Description:</td>
                            <td style="padding: 8px 0; color: #f8fafc;">{event.get('description')}</td>
                        </tr>
                    </table>
                    <div style="margin-top: 20px; font-size: 11px; color: #64748b; border-top: 1px solid #3b3d4a; padding-top: 10px;">
                        This is an automated security alert from AnimoGuard v2.0.
                    </div>
                </div>
            </body>
            </html>
            """

            msg = MIMEMultipart('alternative')
            msg['Subject'] = subject
            msg['From'] = sender
            msg['To'] = ", ".join(recipients)
            msg.attach(MIMEText(html, 'html'))

            # Setup server
            server = smtplib.SMTP(host, port)
            server.starttls()
            server.login(user, password)
            server.sendmail(sender, recipients, msg.as_string())
            server.quit()
            
            print(f"[EMAIL] Alert sent successfully to {len(recipients)} recipients.")
            return True
        except Exception as e:
            print(f"[EMAIL] Failed to send email alert: {e}")
            return False

class SmsNotifier:
    @staticmethod
    def send_alert(event):
        try:
            enabled = database.get_setting('sms_alerts_enabled', '0') == '1'
            if not enabled:
                return False

            sid = database.get_setting('twilio_account_sid', '')
            token = database.get_setting('twilio_auth_token', '')
            from_num = database.get_setting('twilio_from_number', '')
            recipients_str = database.get_setting('sms_recipients', '')

            if not sid or not token or not from_num or not recipients_str:
                print("[SMS] Configuration incomplete. Skipping SMS alert.")
                return False

            recipients = [r.strip() for r in recipients_str.split(',') if r.strip()]
            if not recipients:
                return False

            # Lazy import twilio
            from twilio.rest import Client

            client = Client(sid, token)
            body = (
                f"🚨 AnimoGuard Alert!\n"
                f"Event: {event.get('event_type')}\n"
                f"Subject: {event.get('name')}\n"
                f"Stress: {event.get('stress_score')}%\n"
                f"Camera: {event.get('camera_id')}\n"
                f"Desc: {event.get('description')}"
            )

            success_count = 0
            for to_num in recipients:
                try:
                    client.messages.create(
                        body=body,
                        from_=from_num,
                        to=to_num
                    )
                    success_count += 1
                except Exception as sms_err:
                    print(f"[SMS] Failed to send message to {to_num}: {sms_err}")

            print(f"[SMS] Sent {success_count}/{len(recipients)} alerts successfully.")
            return success_count > 0
        except ImportError:
            print("[SMS] Twilio package is not installed. SMS alerts disabled.")
            return False
        except Exception as e:
            print(f"[SMS] Failed to send SMS alerts: {e}")
            return False
