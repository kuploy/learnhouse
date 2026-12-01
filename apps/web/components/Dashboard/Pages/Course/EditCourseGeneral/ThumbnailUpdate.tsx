import { useCourse, useCourseDispatch } from '@components/Contexts/CourseContext'
import { useOrg } from '@components/Contexts/OrgContext'
import { updateCourse, updateCourseThumbnail } from '@services/courses/courses'
import { getCourseThumbnailMediaDirectory } from '@services/media/media'
import { ArrowBigUpDash, UploadCloud, Image as ImageIcon, Video, Trash2 } from 'lucide-react'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import React, { useState, useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { queryKeys } from '@lib/query/keys'
import UnsplashImagePicker from './UnsplashImagePicker'
import toast from 'react-hot-toast'
import { useTranslation } from 'react-i18next'
import { SafeImage, SafeVideo } from '@components/Objects/SafeImage'
import { revalidateTags } from '@services/utils/ts/requests'

const MAX_FILE_SIZE = 8_000_000; // 8MB for images
const MAX_VIDEO_FILE_SIZE = 100_000_000; // 100MB for videos
const VALID_IMAGE_MIME_TYPES = ['image/jpeg', 'image/jpg', 'image/png'] as const;
const VALID_VIDEO_MIME_TYPES = ['video/mp4', 'video/webm'] as const;

type ValidImageMimeType = typeof VALID_IMAGE_MIME_TYPES[number];
type ValidVideoMimeType = typeof VALID_VIDEO_MIME_TYPES[number];

type ThumbnailUpdateProps = {
  thumbnailType: 'image' | 'video' | 'both';
}

type TabType = 'image' | 'video';

function ThumbnailUpdate({ thumbnailType }: ThumbnailUpdateProps) {
  const { t } = useTranslation()
  const imageInputRef = useRef<HTMLInputElement>(null);
  const videoInputRef = useRef<HTMLInputElement>(null);
  const course = useCourse() as any
  const courseDispatch = useCourseDispatch()
  const session = useLHSession() as any;
  const org = useOrg() as any
  const queryClient = useQueryClient()
  const [localThumbnail, setLocalThumbnail] = useState<{ file: File; url: string; type: 'image' | 'video' } | null>(null)
  const [isLoading, setIsLoading] = useState(false)
  const [isRemoving, setIsRemoving] = useState(false)
  const [showUnsplashPicker, setShowUnsplashPicker] = useState(false)
  const [activeTab, setActiveTab] = useState<TabType>('image')
  const withUnpublishedActivities = course ? course.withUnpublishedActivities : false
  // Read at the moment the remove request comes back, so an edit typed while it was in
  // flight is not treated as part of the removal.
  const isSavedRef = useRef(course.isSaved)
  isSavedRef.current = course.isSaved

  // Set initial active tab based on thumbnailType
  useEffect(() => {
    if (thumbnailType === 'video') {
      setActiveTab('video');
    } else {
      setActiveTab('image');
    }
  }, [thumbnailType]);

  // Cleanup blob URLs when component unmounts or when thumbnail changes
  useEffect(() => {
    return () => {
      if (localThumbnail?.url) {
        URL.revokeObjectURL(localThumbnail.url);
      }
    };
  }, [localThumbnail]);

  const showError = (message: string) => {
    toast.error(message, {
      duration: 3000,
      position: 'top-center',
    });
  };

  const validateFile = (file: File, type: 'image' | 'video'): boolean => {
    if (type === 'image') {
      if (!VALID_IMAGE_MIME_TYPES.includes(file.type as ValidImageMimeType)) {
        showError(`Invalid file type: ${file.type}. Please upload only PNG or JPG/JPEG images`);
        return false;
      }

      if (file.size > MAX_FILE_SIZE) {
        showError(`File size (${(file.size / 1024 / 1024).toFixed(2)}MB) exceeds the 8MB limit`);
        return false;
      }
    } else {
      if (!VALID_VIDEO_MIME_TYPES.includes(file.type as ValidVideoMimeType)) {
        showError(`Invalid file type: ${file.type}. Please upload only MP4 or WebM videos`);
        return false;
      }

      if (file.size > MAX_VIDEO_FILE_SIZE) {
        showError(`File size (${(file.size / 1024 / 1024).toFixed(2)}MB) exceeds the 100MB limit`);
        return false;
      }
    }

    return true;
  }

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>, type: 'image' | 'video') => {
    const file = event.target.files?.[0];
    
    if (!file) {
      showError('Please select a file');
      return;
    }
    
    if (!validateFile(file, type)) {
      event.target.value = '';
      return;
    }
    
    const blobUrl = URL.createObjectURL(file);
    setLocalThumbnail({ file, url: blobUrl, type });
    await updateThumbnail(file, type);
  }

  const handleUnsplashSelect = async (imageUrl: string) => {
    try {
      setIsLoading(true);
      const response = await fetch(imageUrl);
      const blob = await response.blob();
      
      if (!VALID_IMAGE_MIME_TYPES.includes(blob.type as ValidImageMimeType)) {
        throw new Error('Invalid image format from Unsplash');
      }

      const file = new File([blob], `unsplash_${Date.now()}.jpg`, { type: blob.type });
      
      if (!validateFile(file, 'image')) {
        return;
      }

      const blobUrl = URL.createObjectURL(file);
      setLocalThumbnail({ file, url: blobUrl, type: 'image' });
      await updateThumbnail(file, 'image');
    } catch (_err) {
      showError('Failed to process Unsplash image');
      setIsLoading(false);
    }
  }

  // FORK: the editor is mounted with withUnpublishedActivities, and that variant of the
  // course query uses a raw key, so invalidating only the canonical one leaves the preview
  // showing the cover that was just replaced or removed.
  const refreshCourse = async () => {
    const cleanUuid = course.courseStructure.course_uuid.replace('course_', '')
    await queryClient.invalidateQueries({ queryKey: queryKeys.courses.meta(cleanUuid) })
    if (withUnpublishedActivities) {
      await queryClient.invalidateQueries({ queryKey: ['course', cleanUuid, 'meta', 'withUnpublished'] })
    }
    await queryClient.invalidateQueries({ queryKey: queryKeys.courses.list(org.slug) })
  }

  // FORK: the provider ignores server data while the course has unsaved edits, so a
  // refetch alone leaves the old cover on screen and the next Save writes it back over
  // the one the server now holds. Put the server's own values into the local structure
  // instead. Not pendingChanges: those would survive a later upload and hide it.
  const applyThumbnailFromServer = (fields: Record<string, string | undefined>) => {
    Object.entries(fields).forEach(([field, value]) => {
      if (value === undefined) return
      courseDispatch({ type: 'updateField', payload: { field, value } })
    })
    // Moving the type dropdown leaves thumbnail_type in pendingChanges, which any later
    // edit merges back on top. Overwrite it with what the server now holds.
    if (fields.thumbnail_type !== undefined && 'thumbnail_type' in (course.pendingChanges ?? {})) {
      courseDispatch({
        type: 'mergePendingChanges',
        payload: { thumbnail_type: fields.thumbnail_type },
      })
    }
    // updateField marks the course unsaved; the server already has this, so a page that
    // was still clean when the request came back stays clean and keeps syncing. Read
    // through the ref, so an edit made while the request was in flight is not dropped.
    if (isSavedRef.current) {
      courseDispatch({ type: 'setIsSaved' })
    }
  }

  // FORK: removing a cover needs no upload, so an operator can take a wrong or sensitive
  // image off a public listing even while object storage is read-only. The course keeps the
  // other kind of cover if it has one, and falls back to the placeholder otherwise.
  const removeThumbnail = async (type: 'image' | 'video') => {
    setIsRemoving(true)
    setIsLoading(true)
    try {
      const hasVideo = Boolean(course.courseStructure.thumbnail_video)
      const payload: Record<string, string> =
        type === 'image'
          ? { thumbnail_image: '', thumbnail_type: hasVideo ? 'video' : 'image' }
          : { thumbnail_video: '', thumbnail_type: 'image' }

      await updateCourse(
        course.courseStructure.course_uuid,
        payload,
        session.data?.tokens?.access_token
      )

      applyThumbnailFromServer(payload)

      setLocalThumbnail(null)
      await refreshCourse()
      // The public course page reads its metadata server-side under the 'courses' tag,
      // so without this it can serve the removed cover for up to the revalidate window.
      await revalidateTags(['courses'], org.slug)
      toast.success(t('dashboard.courses.general.thumbnail.removed'), {
        duration: 3000,
        position: 'top-center',
      })
    } catch (err: any) {
      // updateCourse throws on a failed request rather than returning a flag, so the
      // server's own message only reaches the operator from here.
      showError(err?.message || t('dashboard.courses.general.thumbnail.remove_failed'))
    } finally {
      setIsLoading(false)
      setIsRemoving(false)
    }
  }

  const updateThumbnail = async (file: File, type: 'image' | 'video') => {
    setIsLoading(true);
    try {
      const formData = new FormData();
      formData.append('thumbnail', file);
      formData.append('thumbnail_type', type);

      const res = await updateCourseThumbnail(
        course.courseStructure.course_uuid,
        formData,
        session.data?.tokens?.access_token
      );

      if (res.success === false) {
        showError(res.HTTPmessage);
        return;
      }

      // FORK: the upload endpoint answers with the saved course, so the new filename can
      // go straight into the local structure. Without this, an upload on a page with
      // unsaved edits is overwritten by the next Save — and after a removal that Save
      // put the empty value back over the cover just uploaded.
      applyThumbnailFromServer({
        thumbnail_image: res.data?.thumbnail_image,
        thumbnail_video: res.data?.thumbnail_video,
        thumbnail_type: res.data?.thumbnail_type,
      })

      await refreshCourse()
      await new Promise((r) => setTimeout(r, 1500));

      setLocalThumbnail(null);
      toast.success('Thumbnail updated successfully', {
        duration: 3000,
        position: 'top-center',
      });
    } catch (_err) {
      showError('Failed to update thumbnail');
    } finally {
      setIsLoading(false);
    }
  }

  const getThumbnailUrl = (type: 'image' | 'video') => {
    if (type === 'image') {
      return course.courseStructure.thumbnail_image
        ? getCourseThumbnailMediaDirectory(
            org?.org_uuid,
            course.courseStructure.course_uuid,
            course.courseStructure.thumbnail_image
          )
        : '/empty_thumbnail.png';
    } else {
      return course.courseStructure.thumbnail_video
        ? getCourseThumbnailMediaDirectory(
            org?.org_uuid,
            course.courseStructure.course_uuid,
            course.courseStructure.thumbnail_video
          )
        : undefined;
    }
  };

  const renderThumbnailPreview = () => {
    if (localThumbnail) {
      if (localThumbnail.type === 'video') {
        return (
          <div className="max-w-[480px] mx-auto">
            <SafeVideo
              src={localThumbnail.url}
              className={`${isLoading ? 'animate-pulse' : ''} w-full aspect-video object-cover rounded-lg border border-gray-200`}
              controls
            />
          </div>
        );
      } else {
        return (
          <div className="max-w-[480px] mx-auto">
            <SafeImage
              src={localThumbnail.url}
              alt="Course thumbnail preview"
              className={`${isLoading ? 'animate-pulse' : ''} w-full aspect-video object-cover rounded-lg border border-gray-200`}
            />
          </div>
        );
      }
    }

    const currentThumbnailUrl = getThumbnailUrl(activeTab);
    if (activeTab === 'video' && currentThumbnailUrl) {
      return (
        <div className="max-w-[480px] mx-auto">
          <SafeVideo
            src={currentThumbnailUrl}
            className="w-full aspect-video object-cover rounded-lg border border-gray-200"
            controls
          />
        </div>
      );
    } else if (currentThumbnailUrl) {
      return (
        <div className="max-w-[480px] mx-auto">
          <SafeImage
            src={currentThumbnailUrl}
            alt="Current course thumbnail"
            className="w-full aspect-video object-cover rounded-lg border border-gray-200"
          />
        </div>
      );
    }

    return null;
  };

  const renderTabContent = () => {
    if (isLoading) {
      return (
        <div className="flex justify-center items-center mt-4">
          <div className="font-medium text-sm text-green-800 bg-green-50 rounded-full px-4 py-2 flex items-center">
            <ArrowBigUpDash size={16} className="mr-2 animate-bounce" />
            {isRemoving ? t('dashboard.courses.general.thumbnail.removing') : 'Uploading...'}
          </div>
        </div>
      );
    }

    if (activeTab === 'image') {
      return (
        <div className="flex gap-2 mt-4">
          <input
            ref={imageInputRef}
            type="file"
            className="hidden"
            accept=".jpg,.jpeg,.png"
            onChange={(e) => handleFileChange(e, 'image')}
          />
          <button
            type="button"
            className="flex items-center gap-2 px-4 py-2 text-sm font-medium text-gray-700 bg-white border border-gray-200 rounded-lg hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-blue-500"
            onClick={() => imageInputRef.current?.click()}
          >
            <UploadCloud size={16} />
            {t('dashboard.courses.general.thumbnail.upload_image')}
          </button>
          <button
            type="button"
            className="flex items-center gap-2 px-4 py-2 text-sm font-medium text-gray-700 bg-white border border-gray-200 rounded-lg hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-blue-500"
            onClick={() => setShowUnsplashPicker(true)}
          >
            <ImageIcon size={16} />
            {t('dashboard.courses.general.thumbnail.gallery')}
          </button>
          {course.courseStructure.thumbnail_image && (
            <button
              type="button"
              className="flex items-center gap-2 px-4 py-2 text-sm font-medium text-red-700 bg-white border border-gray-200 rounded-lg hover:bg-red-50 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-red-500"
              onClick={() => removeThumbnail('image')}
            >
              <Trash2 size={16} />
              {t('dashboard.courses.general.thumbnail.remove')}
            </button>
          )}
        </div>
      );
    }

    return (
      <div className="flex gap-2 mt-4">
        <input
          ref={videoInputRef}
          type="file"
          className="hidden"
          accept=".mp4,.webm"
          onChange={(e) => handleFileChange(e, 'video')}
        />
        <button
          type="button"
          className="flex items-center gap-2 px-4 py-2 text-sm font-medium text-gray-700 bg-white border border-gray-200 rounded-lg hover:bg-gray-50 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-blue-500"
          onClick={() => videoInputRef.current?.click()}
        >
          <Video size={16} />
          {t('dashboard.courses.general.thumbnail.upload_video')}
        </button>
        {course.courseStructure.thumbnail_video && (
          <button
            type="button"
            className="flex items-center gap-2 px-4 py-2 text-sm font-medium text-red-700 bg-white border border-gray-200 rounded-lg hover:bg-red-50 focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-red-500"
            onClick={() => removeThumbnail('video')}
          >
            <Trash2 size={16} />
            {t('dashboard.courses.general.thumbnail.remove')}
          </button>
        )}
      </div>
    );
  };

  return (
    <div className="w-full bg-white rounded-xl">
      {/* Tabs Navigation */}
      {thumbnailType === 'both' && (
        <div className="flex border-b border-gray-100">
          <button
            className={`flex items-center gap-2 px-4 py-2.5 text-sm font-medium transition-colors ${
              activeTab === 'image'
                ? 'text-blue-600 border-b-2 border-blue-600 bg-blue-50/50'
                : 'text-gray-600 hover:text-gray-900'
            }`}
            onClick={() => setActiveTab('image')}
          >
            <ImageIcon size={16} />
            {t('dashboard.courses.general.thumbnail.tabs.image')}
          </button>
          <button
            className={`flex items-center gap-2 px-4 py-2.5 text-sm font-medium transition-colors ${
              activeTab === 'video'
                ? 'text-blue-600 border-b-2 border-blue-600 bg-blue-50/50'
                : 'text-gray-600 hover:text-gray-900'
            }`}
            onClick={() => setActiveTab('video')}
          >
            <Video size={16} />
            {t('dashboard.courses.general.thumbnail.tabs.video')}
          </button>
        </div>
      )}

      <div className="p-6">
        <div className="space-y-6">
          {renderThumbnailPreview()}
          {renderTabContent()}
          
          <p className="text-sm text-gray-500">
            {activeTab === 'image' && t('dashboard.courses.general.thumbnail.supported_formats.image')}
            {activeTab === 'video' && t('dashboard.courses.general.thumbnail.supported_formats.video')}
          </p>
        </div>
      </div>
      
      {showUnsplashPicker && (
        <UnsplashImagePicker
          onSelect={handleUnsplashSelect}
          onClose={() => setShowUnsplashPicker(false)}
        />
      )}
    </div>
  )
}

export default ThumbnailUpdate