import boto3
import os

profile = os.environ.get("AWS_PROFILE", "cloudvault")
region = os.environ.get("AWS_DEFAULT_REGION", "ap-southeast-2")
bucket = os.environ.get("S3_BUCKET_NAME")

session = boto3.Session(profile_name=profile, region_name=region)
s3 = session.client("s3")

print("Checking AWS identity...")
print(session.client("sts").get_caller_identity())

print("\nChecking S3 bucket...")
s3.head_bucket(Bucket=bucket)
print("Bucket access successful!")

print("\nChecking bucket objects...")
result = s3.list_objects_v2(Bucket=bucket, MaxKeys=5)
for item in result.get("Contents", []):
    print(item["Key"])

print("\nS3 connection test completed.")